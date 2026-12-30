# Rastrum discussions

Keeps the [discussions](https://github.com/fenneltheloon/rastrum/discussions) of
[Rastrum](https://github.com/fenneltheloon/rastrum) and the forums of its
[Discord server](https://discord.gg/eanTRx9YuY) the same.

A question asked on Discord is hard to find a year later, and one asked on
GitHub is not seen by the people who chat. So this bot
keeps the two the same: a topic in one place is also in the other, with all its
replies.

## What it does

Every category on GitHub has its place on Discord:

| GitHub category | Discord channel |
| --- | --- |
| Announcements | the text channel `#announcements`, where each message is a topic, with a thread for the replies |
| Q&A | the forum `#help` |
| General | the forum `#general-topics` |
| Polls | the forum `#polls` |
| any other, also a new one | a forum with the name of the category |

The bot makes the forums that are missing. If one is deleted on Discord, it
stays deleted, and its category is not copied anymore. A forum can get another
name on Discord without losing its category.

- **Topics.** A new discussion becomes a forum post and a new forum post becomes a
  discussion, each with a link to the other. So does a message in `#announcements`,
  whose first line is the title. Topics that were more than a week
  old when the bot first saw them are left alone.
- **Replies** are copied both ways, for as long as the topic exists. On GitHub, a
  reply to a message goes under the comment it belongs to. On Discord it is a
  message that names and links what it replies to.
- **Polls** are copied as a list of options with a link to vote, since neither
  side lets a program vote for somebody. GitHub doesn't let a program start a poll
  either, so one from Discord is an ordinary discussion under General.
- **Edits** of a post and of a title change the copy.
- **Deleting** a reply or a whole topic deletes its copy, with the replies that
  others wrote there. Deleting only the copy leaves the original, and the bot does
  not copy it again. When a whole forum is deleted, nothing on GitHub is.
- **Closing** and **locking** a topic, and undoing that, does the same on the other
  side. A message on Discord opens a closed topic again, since Discord does that.
  A post that Discord itself puts away after some quiet days stays open on GitHub.
  Nothing is copied to a locked topic.

What is written on Discord is on GitHub within a few seconds, and the other way
around within half a minute.

A copy on Discord has the name and the picture of its author on GitHub. On
GitHub it is from the bot, and starts with the author's name on Discord. A long
post is cut off on Discord, with a link to the rest. Files attached on Discord
are only named, since Discord's addresses for them stop working. `@names` are
broken, so that a copy notifies nobody. What other bots write is not copied.

What people write in these forums and threads is public on GitHub too. The
forums' guidelines on Discord have to say so; those that the bot makes do.

## Setting it up

The bot is a container image, `ghcr.io/fenneltheloon/rastrum-discussions`. It runs
on any machine with Docker. It only makes connections from there, so it needs
neither a domain nor an open port. Once, by someone who manages both the server
and the repository:

1. In Discord's [developer
   portal](https://discord.com/developers/applications), make a *New Application*. Under *Bot*, turn on
   *Message Content Intent*, then press *Reset Token* and copy the
   token. Anyone who has it can write as the bot.
1. Copy the *Application ID* from *General Information*, put it in this
   address, and open it to add the bot to the server. The number is the
   permissions: to see channels and their history, to write messages with links,
   to start threads, and to manage channels, threads and webhooks.
   ```
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=326954470416
   ```
1. [Make
   a GitHub App](https://github.com/settings/apps/new?name=Rastrum+forum&url=https://github.com/fenneltheloon/rastrum&public=false&webhook_active=false&discussions=write); the link fills in the form. Its name is who the copies on
   GitHub are from. The one permission it needs is *Discussions: Read and
   write*. Note its *App ID*.
1. On the app's page, *Generate a private key*, which downloads a `.pem`
   file, and under *Install App* install it on the `rastrum` repository only.
1. Run it with Docker Compose, with the three values filled in. Every line of the
   key has to be indented like the first.
   [`compose.yaml`](compose.yaml) is that file.

If only some may write in `#announcements`, give the bot's role *Create Public
Threads* in that channel, and give everyone *Send Messages in Threads*.

On TrueNAS, that goes in *Apps → Discover Apps → Install via YAML*. The app's
log says `Copying between fenneltheloon/rastrum and Discord` when all is well, and
otherwise what is missing.

The *Bot* workflow publishes the image after each change on
`main`. The first time, GitHub makes the package private: change that under
*Package settings → Change visibility*. To take a new version, pull the
image again and restart the container.

Which category goes where is in `NAMES` and `TEXT` in `on_discord.py`,
and `INSTEAD` in `on_github.py`.

## How it works

There is one operation, `Bridge.sync` in `bridge.py`: read both halves of a topic,
and do what is missing. Discord tells the bot when something happens in a
thread. GitHub it asks every 20 seconds, since GitHub could only tell a public
address. Every half hour, and when it starts, it looks at all recent topics, so
what happened while it was off is copied then.

A small database in `/data` holds what is a copy of what. Each copy also says it
itself, in a comment on GitHub and in the link of the last line on Discord, so
that without the database the bot finds everything again and copies nothing
twice. Only the copies that a moderator deleted would come back.

The tests run it against a pretended Discord and GitHub:

```sh
pip install -r requirements.txt
python3 -m unittest
```
