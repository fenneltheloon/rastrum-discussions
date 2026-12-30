"""Keeps a discussion on GitHub and a post in a Discord forum the same.

There is one operation, `Bridge.sync`: read both halves of a topic and do what
is missing. Whatever happened, and however late the bot hears of it, the answer
is the same, so a restart or an outage needs nothing special.
"""

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

log = logging.getLogger("discussions")

# Topics that are older when the bot first sees them are left alone, so that
# turning it on doesn't copy everything from before.
WINDOW = timedelta(days=7)


class SetupError(Exception):
    """Something that the person who runs the bot has to put right."""


@dataclass
class Post:
    """An opening post or a reply."""

    id: str
    author: str
    body: str
    url: str
    created: datetime
    version: str = ""  # differs after an edit
    avatar: str | None = None
    reply_to: str | None = None
    mine: bool = False  # written by this bot
    bot: bool = False  # written by any bot
    copy_of: str | None = None  # of mine: the id (Discord) or address (GitHub) of the original


@dataclass
class Topic:
    id: str  # number of the discussion, or id of the thread
    title: str
    place: str | None  # category that is copied, or None
    created: datetime
    locked: bool
    posts: list[Post] = field(default_factory=list)  # oldest first
    other: str | None = None  # the other half, where the bot's own words name it
    closed: bool | None = False  # None: a thread that Discord put away because it was quiet
    touched: bool = False  # the bot opened the thread again, to write in it

    def find(self, id):
        return next((p for p in self.posts if p.id == id), None)


class Store:
    """What is a copy of what. The ids of the two services can't be confused:
    those of Discord are digits only."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, autocommit=True)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS topics (
                discussion TEXT PRIMARY KEY, thread TEXT UNIQUE NOT NULL, title TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS posts (
                source TEXT PRIMARY KEY, copy TEXT UNIQUE NOT NULL, discussion TEXT NOT NULL, version TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS states (
                discussion TEXT PRIMARY KEY, closed INTEGER NOT NULL, locked INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS forums (category TEXT PRIMARY KEY, forum TEXT NOT NULL);
        """)

    def _one(self, sql, *values):
        return self.db.execute(sql, values).fetchone()

    def forums(self):
        """GitHub category -> Discord forum."""
        return dict(self.db.execute("SELECT * FROM forums"))

    def match(self, category, forum):
        self.db.execute("INSERT OR REPLACE INTO forums VALUES (?, ?)", (category, forum))

    def topic(self, id):
        """(discussion, thread, title) of either half."""
        return self._one("SELECT * FROM topics WHERE discussion = ? OR thread = ?", id, id)

    def link(self, discussion, thread, title):
        self.db.execute("INSERT OR REPLACE INTO topics VALUES (?, ?, ?)", (discussion, thread, title))

    def unlink(self, discussion):
        for table in ("topics", "posts", "states"):
            self.db.execute(f"DELETE FROM {table} WHERE discussion = ?", (discussion,))

    def state(self, discussion):
        """Whether both halves were closed, and locked, when they were last the same."""
        closed, locked = self._one("SELECT closed, locked FROM states WHERE discussion = ?", discussion) or (0, 0)
        return bool(closed), bool(locked)

    def set_state(self, discussion, closed, locked):
        self.db.execute("INSERT OR REPLACE INTO states VALUES (?, ?, ?)", (discussion, closed, locked))

    def copied(self, source):
        """(copy, version) of an original."""
        return self._one("SELECT copy, version FROM posts WHERE source = ?", source)

    def original(self, copy):
        found = self._one("SELECT source FROM posts WHERE copy = ?", copy)
        return found and found[0]

    def counterpart(self, id):
        copied = self.copied(id)
        return copied[0] if copied else self.original(id)

    def record(self, source, copy, discussion, version):
        self.db.execute("INSERT OR REPLACE INTO posts VALUES (?, ?, ?, ?)", (source, copy, discussion, version))

    def forget(self, source):
        self.db.execute("DELETE FROM posts WHERE source = ?", (source,))

    def posts(self, discussion):
        return self.db.execute("SELECT source, copy FROM posts WHERE discussion = ?", (discussion,)).fetchall()


class Bridge:
    """`github` and `discord` have the same methods; see on_github.py."""

    def __init__(self, github, discord, store, now=lambda: datetime.now(timezone.utc)):
        self.github, self.discord, self.store, self.now = github, discord, store, now

    async def sync(self, id):
        """Brings the topic up to date that has this discussion or thread."""
        if linked := self.store.topic(id):
            here, there = await self.github.topic(linked[0]), await self.discord.topic(linked[1])
            if not here or not there:
                return await self._gone(linked[0], linked[1], here, there)
        else:
            here, there = await self._pair(id)
        if not here or not there:
            return  # It isn't for us.
        self._learn(here, there)
        await self._title(here, there)
        await self._delete(here, there)
        await self._copy(here, there)
        await self._state(here, there)

    async def _gone(self, discussion, thread, here, there):
        """Deletes the copy of a topic that was deleted. When it was the copy
        that was deleted, the original stays."""
        from_discord = self.store.copied(thread) is not None
        side, copies, copy = (self.discord, self.github, here) if from_discord else (self.github, self.discord, there)
        if not copy or (there if from_discord else here):
            return
        # Not when a whole forum is gone, or the bot can't see the repository.
        if not await side.standing(copy):
            log.error("Not deleting the copy of %s: its whole forum is gone", discussion)
            return
        with trying("delete", copy.posts[0].url if copy.posts else copy.id):
            await copies.delete_topic(copy)
            self.store.unlink(discussion)
            log.info("Deleted the copy of a topic that was deleted: %s", copy.title)

    async def _state(self, here, there):
        """Closes and locks both halves, or opens them, after one of them."""
        closed, locked = self.store.state(here.id)
        now_closed = not closed if (not closed) in (here.closed, there.closed) else closed
        now_locked = not locked if (not locked) in (here.locked, there.locked) else locked
        with trying("close or open", here.id):
            if (here.closed, here.locked) != (now_closed, now_locked):
                await self.github.set_state(here, now_closed, now_locked)
            # One that was put away may stay so, whatever the state.
            closed_there = False if there.touched else now_closed if there.closed is None else there.closed
            if (closed_there, there.locked) != (now_closed, now_locked):
                await self.discord.set_state(there, now_closed, now_locked)
            self.store.set_state(here.id, now_closed, now_locked)

    async def _pair(self, id):
        """Finds or makes the other half of a topic that the store doesn't know."""
        # Lengths differ: a discussion has a small number, a thread a snowflake.
        side, other = (self.discord, self.github) if len(id) > 15 else (self.github, self.discord)
        topic = await side.topic(id)
        if not topic or not topic.place or not topic.posts:
            return None, None
        if topic.other:
            match = await other.topic(topic.other)
            if match:
                self._link(side, topic, match)
        else:
            first = topic.posts[0]
            if first.mine or first.bot or topic.locked or self.now() - topic.created > WINDOW:
                return None, None
            if topic.place not in self.discord.forums:
                return None, None  # Its forum was deleted, or could not be made.
            made, copy, url = await other.create(topic.place, topic.title, first)
            discussion, thread = (topic.id, made) if side is self.github else (made, topic.id)
            self.store.link(discussion, thread, topic.title)
            self.store.record(first.id, copy, discussion, first.version)
            log.info("Copied %s to %s", first.url, url)
            await side.notice(topic, made, url)
            match = await other.topic(made)
        return (topic, match) if side is self.github else (match, topic)

    def _link(self, side, topic, match):
        here, there = (topic, match) if side is self.github else (match, topic)
        copy = here.posts and here.posts[0].mine
        self.store.link(here.id, there.id, (there if copy else here).title)

    def _learn(self, here, there):
        """Takes from the copies what they are copies of. That is in the store,
        unless the bot stopped at the wrong moment or lost its database."""
        address = {p.url: p.id for p in here.posts}
        for side, resolve in ((here, lambda x: x), (there, address.get)):
            other = there if side is here else here
            for post in side.posts:
                source = post.mine and post.copy_of and other.find(resolve(post.copy_of))
                if source and not source.mine and not self.store.copied(source.id) and not self.store.original(post.id):
                    self.store.record(source.id, post.id, here.id, source.version)

    async def _title(self, here, there):
        _, _, known = self.store.topic(here.id)
        # The thread's id is also that of its opening post.
        source, copy, side = (there, here, self.github) if self.store.copied(there.id) else (here, there, self.discord)
        if source.title != known and not copy.locked:
            with trying("rename", copy.id):
                await side.rename(copy, source.title)
                self.store.link(here.id, there.id, source.title)
                # Some copies have the title in the opening post too, so edit that.
                first = source.posts[0].id if source.posts else ""
                if copied := self.store.copied(first):
                    self.store.record(first, copied[0], here.id, "another title")

    async def _delete(self, here, there):
        """Deletes the copies of replies that were deleted. Never a whole topic,
        in which others may have replied."""
        for source, copy in self.store.posts(here.id):
            of_discord = source.isdigit()
            origin, other = (there, here) if of_discord else (here, there)
            side, copies = (self.discord, self.github) if of_discord else (self.github, self.discord)
            opening = source == there.id or copy == there.id
            if opening or origin.find(source) or other.locked:
                continue
            with trying("delete the copy of", source):
                # Ask again for this one, rather than trust a list to be whole.
                if not await side.gone(origin, source):
                    continue
                if post := other.find(copy):
                    await copies.delete(other, copy)
                    other.posts.remove(post)
                    log.info("Deleted %s, whose original is gone", post.url)
                self.store.forget(source)

    async def _copy(self, here, there):
        work = [(p, here, there, self.discord) for p in here.posts] + [(p, there, here, self.github) for p in there.posts]
        for post, origin, other, side in sorted(work, key=lambda w: w[0].created):
            if post.mine or post.bot or other.locked:
                continue
            copied = self.store.copied(post.id)
            with trying("copy", post.url):
                if not copied:
                    if post.id == there.id or post is here.posts[0]:
                        continue  # An opening post, whose topic was linked without it.
                    parent = post.reply_to and origin.find(post.reply_to)
                    target = parent and other.find(self.store.counterpart(parent.id))
                    made = await side.reply(other, post, parent, target)
                    self.store.record(post.id, made.id, here.id, post.version)
                    other.posts.append(made)
                    log.info("Copied %s to %s", post.url, made.url)
                # A copy that is gone was deleted by a moderator, and stays gone.
                elif copied[1] != post.version and other.find(copied[0]):
                    parent = post.reply_to and origin.find(post.reply_to)
                    target = parent and other.find(self.store.counterpart(parent.id))
                    await side.edit(other, copied[0], post, parent, target)
                    self.store.record(post.id, copied[0], here.id, post.version)
                    log.info("Edited the copy of %s", post.url)


class trying:
    """Logs what goes wrong with one post, so that the rest still goes on. The
    next look at the topic tries again."""

    def __init__(self, what, which):
        self.what = f"{what} {which}"

    def __enter__(self):
        pass

    def __exit__(self, kind, error, trace):
        if isinstance(error, Exception):
            log.error("Could not %s: %s: %s", self.what, kind.__name__, error)
            return True
