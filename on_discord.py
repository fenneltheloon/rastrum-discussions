"""The Discord half: posts in forum channels, over discord.py.

Copies are sent through a webhook in the forum, which lets each have the name
and the picture of its author.
"""

import logging
import re
from datetime import timedelta

import discord

import text
from bridge import Post, SetupError, Topic
from on_github import INSTEAD

log = logging.getLogger("discussions")

# The forum of a GitHub category has the name of the category, but for these.
# #general is for chatting.
NAMES = {"q-a": "help", "general": "general-topics"}

# An ordinary text channel. Each message in it is a topic, with a thread for the
# replies. Such a thread has the id of its message, as one in a forum does.
TEXT = {"announcements"}

SILENT = discord.AllowedMentions.none()
SAID = (discord.MessageType.default, discord.MessageType.reply)


def number(url):
    """The discussion that an address on GitHub is in."""
    found = url and re.search(r"/discussions/(\d+)", url)
    return found and found[1]


def headline(message):
    """A title for a message, which has none: its first line, without Markdown."""
    line = next(filter(None, (re.sub(r"[*_`#~|>]|https?://\S+", "", s).strip() for s in body(message).splitlines())), "Announcement")
    return text.shorten(" ".join(line.split()), 100)


def body(message):
    # Mentions as names; it also breaks @everyone.
    said = message.clean_content
    said = re.sub(r"<a?(:\w+:)\d+>", r"\1", said)
    for part in message.message_snapshots:
        said += "\n\n*Forwarded:*\n\n" + "\n".join("> " + line for line in part.content.splitlines())
    said += "".join(f"\n\n*Sticker: {s.name}*" for s in message.stickers)
    if message.poll:
        said += f"\n\n**{message.poll.question}** ([vote on Discord]({message.jump_url}))\n"
        said += "\n".join(f"- {a.text}" for a in message.poll.answers)
    # Discord's addresses of files stop working after a day or so.
    if names := ", ".join(f"`{a.filename.replace('`', '')}`" for a in message.attachments):
        said += f"\n\n*Attached, see [the message on Discord]({message.jump_url}):* {names}"
    return said.strip()


class Discord:
    def __init__(self, client, guild, store):
        self.client, self.guild_id, self.store = client, int(guild), store
        self.forums = {}  # GitHub category -> forum
        self.places = {}  # the other way around
        self.hooks = {}  # forum -> webhook

    async def start(self, categories):
        """Finds or makes what the bot needs on the server. Raises when it may not."""
        # Asked here, since signing in without it, again and again, would make
        # Discord revoke the token.
        flags = (await self.client.application_info()).flags
        if not (flags.gateway_message_content or flags.gateway_message_content_limited):
            raise SetupError("Turn on Message Content Intent for the bot, in Discord's developer portal.")
        self.guild = await self.client.fetch_guild(self.guild_id)
        await self.match(categories)

    async def match(self, categories):
        """Finds the forum of each category, and makes those that are missing."""
        everything = await self.guild.fetch_channels()
        kinds = {True: discord.TextChannel, False: discord.ForumChannel}
        known = self.store.forums()
        beside = next((c for c in everything if c.name in NAMES.values() and isinstance(c, discord.ForumChannel)), None)
        for place, category in categories.items():
            name = NAMES.get(place, place)
            forums = {c.id: c for c in everything if isinstance(c, kinds[place in TEXT])}
            named = {c.name: c for c in forums.values()}
            # By its id first, so that a forum can get another name.
            forum = forums.get(int(known.get(place, 0))) or named.get(name)
            try:
                if not forum and place in TEXT:
                    log.error("There is no text channel #%s, so %s is not copied", name, category["name"])
                elif not forum and place not in known:
                    forum = await self._make(name, category, beside)
                    log.info("Made the forum #%s", name)
                if forum:
                    await self._hook(forum.id)
            except discord.Forbidden as error:
                log.error("Not copying %s, for a missing permission on Discord: %s", category["name"], error)
                forum = None
            if forum:
                self.store.match(place, str(forum.id))
                self.forums[place], self.places[forum.id] = forum.id, place
            elif old := self.forums.pop(place, None):
                del self.places[old]

    async def _make(self, name, category, beside):
        about = f"{category['description'] or category['name']}\n\nPosts and replies here are also published on GitHub, under your Discord name."
        section = discord.Object(beside.category_id) if beside and beside.category_id else None
        return await self.guild.create_forum(name, topic=about, category=section)

    async def _hook(self, forum):
        if forum not in self.hooks:
            channel = await self.client.fetch_channel(forum)
            found = [w for w in await channel.webhooks() if w.user == self.client.user and w.token]
            self.hooks[forum] = found[0] if found else await channel.create_webhook(name="GitHub Discussions")
        return self.hooks[forum]

    def url(self, thread, message=None):
        return f"https://discord.com/channels/{self.guild_id}/{thread}" + (f"/{message}" if message else "")

    def _post(self, message, thread):
        mine = message.author == self.client.user or message.webhook_id in {w.id for w in self.hooks.values()}
        replies = message.type is discord.MessageType.reply and message.reference
        return Post(
            id=str(message.id), author=message.author.display_name, body=body(message),
            url=self.url(thread, message.id), created=message.created_at, version=str(message.edited_at or ""),
            reply_to=str(message.reference.message_id) if replies else None, mine=mine,
            bot=message.author.bot or bool(message.webhook_id),
            copy_of=text.read_discord(message.content)[0] if mine else None,
        )  # fmt: skip

    async def recent(self):
        """The topics in which something may have happened."""
        found = [t for t in await self.guild.active_threads() if t.parent_id in self.places]
        for id in self.places:
            forum = await self.client.fetch_channel(id)
            found += [t async for t in forum.archived_threads(limit=25)]
            if self.places[id] in TEXT:
                found += [m async for m in forum.history(limit=25)]
        return [str(t.id) for t in found]

    async def _thread(self, topic):
        """The topic's thread, to write in."""
        id = topic.id
        try:
            thread = await self.client.fetch_channel(int(id))
        except discord.NotFound:
            # A message without a thread, which gets one.
            if not (first := await self._message(id)):
                raise
            known = self.store.topic(id)
            return await first.create_thread(name=text.shorten(known[2], 100) if known else headline(first))
        # Nothing in an archived thread can be changed, and a locked one isn't
        # written to at all.
        if thread.archived and not thread.locked:
            topic.touched = True
            thread = await thread.edit(archived=False)
        return thread

    async def _message(self, id):
        """The message in a text channel that starts a topic, if it is there."""
        for place in TEXT & self.forums.keys():
            channel = await self.client.fetch_channel(self.forums[place])
            try:
                message = await channel.fetch_message(int(id))
            except discord.NotFound:
                continue
            if message.type is discord.MessageType.default:
                return message

    async def topic(self, id):
        first = await self._message(id)
        try:
            thread = await self.client.fetch_channel(int(id))
        except discord.NotFound:
            if not first:
                return None
            if not self.store.topic(id):
                place = self.places[first.channel.id]
                post = self._post(first, id)
                return Topic(id=id, title=headline(first), place=place, created=post.created, locked=False, posts=[post],
                             other=number(post.copy_of))  # fmt: skip
            # Here rather than in `create`, so that it is tried again when the
            # bot was not allowed to.
            thread = await self._thread(Topic(id, "", None, first.created_at, False))
        if not first and self.places.get(thread.parent_id) in TEXT:
            return None  # Of a deleted message, its thread stays.
        messages = [m async for m in thread.history(limit=None, oldest_first=True)]
        if first and self.places.get(thread.parent_id) in TEXT:
            messages.insert(0, first)
        posts = [self._post(m, thread.id) for m in messages if m.type in SAID]
        opened = bool(posts) and posts[0].id == id
        notices = (text.read_discord(m.content)[1] for m in messages if m.author == self.client.user)
        # Discord also archives a thread by itself, after some time without messages.
        last = messages[-1].created_at if messages else discord.utils.snowflake_time(thread.id)
        quiet = thread.archived and thread.archive_timestamp >= last + timedelta(minutes=thread.auto_archive_duration)
        other = (posts[0].copy_of if opened else None) or next(filter(None, notices), None)
        return Topic(
            # Without its opening post there is nothing to make a topic of.
            id=id, title=thread.name, place=self.places.get(thread.parent_id) if opened else None,
            created=thread.created_at or discord.utils.snowflake_time(thread.id), locked=thread.locked,
            closed=None if quiet else thread.archived, posts=posts, other=number(other),
        )  # fmt: skip

    @staticmethod
    def _name(post):
        """Discord refuses names with its own in them."""
        return "GitHub user" if re.search("discord|clyde", post.author, re.I) else post.author

    def _text(self, topic, post, parent, target):
        return text.for_discord(post, (parent.author if not parent.mine else target.author, target.url) if target else None)

    async def create(self, place, title, post):
        hook = await self._hook(self.forums[place])
        words, about = text.for_discord(post), {"thread_name": text.shorten(title, 100)}
        if place in TEXT:
            words, about = text.for_discord(post, title=title), {}
        made = await hook.send(
            words, **about, username=self._name(post),
            avatar_url=post.avatar, allowed_mentions=SILENT, wait=True,
        )  # fmt: skip
        # A thread in a forum has the id of its opening post.
        return str(made.id), str(made.id), self.url(made.id)

    async def notice(self, topic, number, url):
        thread = await self._thread(topic)
        await thread.send(text.notice_for_discord(url), allowed_mentions=SILENT)

    async def reply(self, topic, post, parent, target):
        thread = await self._thread(topic)
        hook = await self._hook(thread.parent_id)
        try:
            made = await hook.send(
                self._text(topic, post, parent, target), thread=thread, username=self._name(post),
                avatar_url=post.avatar, allowed_mentions=SILENT, wait=True,
            )  # fmt: skip
        except discord.NotFound:
            self.hooks.pop(thread.parent_id, None)  # Somebody deleted the webhook. The next try makes another.
            raise
        return Post(
            id=str(made.id), author=post.author, body="", url=self.url(thread.id, made.id), created=made.created_at,
            mine=True, bot=True, copy_of=post.url,
        )  # fmt: skip

    async def edit(self, topic, id, post, parent, target):
        thread = await self._thread(topic)
        hook = await self._hook(thread.parent_id)
        words, where = self._text(topic, post, parent, target), {"thread": thread}
        if id == topic.id and topic.place in TEXT:
            words, where = text.for_discord(post, title=self.store.topic(id)[2]), {}  # In the channel itself.
        await hook.edit_message(int(id), content=words, **where, allowed_mentions=SILENT)

    async def rename(self, topic, title):
        thread = await self._thread(topic)
        await thread.edit(name=text.shorten(title, 100))

    async def delete(self, topic, id):
        thread = await self._thread(topic)
        hook = await self._hook(thread.parent_id)
        await hook.delete_message(int(id), thread=thread)

    async def set_state(self, topic, closed, locked):
        thread = await self.client.fetch_channel(int(topic.id))
        await thread.edit(archived=closed, locked=locked)

    async def delete_topic(self, topic):
        """Deletes the thread, and in a text channel its message."""
        thread = await self.client.fetch_channel(int(topic.id))
        if self.places.get(thread.parent_id) in TEXT:
            hook = await self._hook(thread.parent_id)
            await hook.delete_message(int(topic.id))
        await thread.delete()

    async def standing(self, copy):
        """Whether the forums are still there in which this discussion can have
        been written, so that a thread that isn't there was deleted by itself."""
        for place in [p for p in {copy.place, *INSTEAD} if INSTEAD.get(p, p) == copy.place]:
            if place not in self.forums and place != copy.place:
                continue
            try:
                await self.client.fetch_channel(self.forums[place])
            except (KeyError, discord.NotFound):
                return False
        return True

    async def gone(self, topic, id):
        thread = await self.client.fetch_channel(int(topic.id))
        try:
            await thread.fetch_message(int(id))
        except discord.NotFound:
            return True
        return False
