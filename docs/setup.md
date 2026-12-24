# Setup

The [README](../README.md#set-it-up) has the short version. This page covers the rest.

## What you need

- **Linux.** The code looks for macOS profiles too, but I haven't tried it there. Windows isn't supported.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, which downloads the right Python for you.
- **Mail stored on your computer.** For each IMAP account in Thunderbird, open Account Settings > Synchronization & Storage and turn on "Keep messages for this account on this computer". Folders must use the default "File per folder" (mbox) storage.
- **For the add-on:** Thunderbird 140 or later that can start local programs, so a distribution package such as Debian's and not the Flatpak or Snap. It also needs `/usr/bin/python3`.

## The add-on

Reading and searching work without it. It adds tags, stars, live read state and moving mail to Trash.

`uv run thunderbird-mcp install-addon` does two things:

1. It tells Thunderbird where the helper program is, in `~/.mozilla/native-messaging-hosts/`.
2. It builds the add-on into the `dist` folder.

Install that `.xpi` file through Add-ons Manager > gear menu > Install Add-on From File. Then reconnect the server with `/mcp` in Claude Code, or start a new session.

It asks for permission to see your accounts, read messages, move messages, list tags and talk to the helper program. It doesn't ask to change messages, send them or delete them permanently.

## Moving from the Flatpak to the Debian package

1. Quit the Flatpak Thunderbird. Then install the package and copy your profile. The original stays as a backup:

   ```sh
   sudo apt install thunderbird
   [ -e ~/.thunderbird ] && echo "already exists, stop here" || cp -a ~/.var/app/org.mozilla.thunderbird_esr/.thunderbird ~/.thunderbird
   ```

2. Run `/usr/bin/thunderbird -P` and pick the existing profile. Check that your accounts and filters are there.
3. Install the add-on as above.

Don't run both Thunderbirds at once. When the new one works, `flatpak uninstall org.mozilla.thunderbird_esr` removes the old app.

## Settings

All settings are environment variables. Add them when you connect the server, for example `claude mcp add -e THUNDERBIRD_MCP_ATTACHMENTS=/some/folder ...`.

| Variable | What it sets | Default |
| :--- | :--- | :--- |
| `THUNDERBIRD_PROFILE` | The Thunderbird profile to read | The most recently used one |
| `THUNDERBIRD_MCP_ATTACHMENTS` | Where attachments are saved | `~/Downloads/thunderbird-attachments` |

## Updating

Get the new code, then start a new Claude session. The index updates itself, and the first search after an update can take up to a minute. If results say the add-on is an older version, run `install-addon` again and install the new file.

## Common problems

- **"Can't reach the Thunderbird add-on".** Thunderbird is closed, or the add-on is off or not installed. Searching and reading still work.
- **The add-on stopped working after you moved this folder.** Thunderbird starts the helper from here, so run `install-addon` again.
- **Mail is missing.** Check that Thunderbird has finished downloading it and keeps that account on this computer.
- **The first search is slow.** It builds the index. `uv run thunderbird-mcp index` does that ahead of time.
- **"run the search again".** The folder changed since the search, so the old result no longer points to the right message.
