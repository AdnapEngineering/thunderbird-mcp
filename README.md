# thunderbird-mcp

MCP server for a local Thunderbird profile.

- **Reading** (`list_accounts`, `search_messages`, `get_message`, `save_attachment`) uses the profile's offline mbox files. It can lag behind the server.
- **Attachments** are saved to `~/Downloads/thunderbird-attachments`, and never replace a file. Set `THUNDERBIRD_MCP_ATTACHMENTS` to use another folder.
- **Clearing out senders** (`preview_trash`, then `trash_messages`) goes through a small Thunderbird add-on, so it sees live folders and Thunderbird syncs the move. Messages go to the account's Trash. The add-on doesn't request the `messagesDelete` permission, so it can't delete permanently.

```
Claude -> MCP server -> Unix socket ($XDG_RUNTIME_DIR/thunderbird-mcp.sock, 0600) -> host.py -> add-on -> Thunderbird
```

Thunderbird starts `src/thunderbird_mcp/host.py` itself. If this project folder moves, run `install-addon` again.

## Setup

The add-on needs a Thunderbird that can start local programs, so the Debian package and not the Flatpak.

1. Quit the Flatpak Thunderbird, then install and copy the profile (the original stays as a backup):

   ```sh
   sudo apt install thunderbird
   [ -e ~/.thunderbird ] && echo "already exists, stop here" || cp -a ~/.var/app/org.mozilla.thunderbird_esr/.thunderbird ~/.thunderbird
   ```

2. Run `/usr/bin/thunderbird -P` and pick the existing profile. Check that the accounts and filters are there.
3. Register the host and build the add-on:

   ```sh
   uv run --directory ~/projects/thunderbird-mcp thunderbird-mcp install-addon
   ```

4. In Thunderbird: Add-ons Manager > gear menu > Install Add-on From File > `dist/thunderbird-mcp-bridge-0.1.0.xpi`.
5. In Claude Code, reconnect the server with `/mcp`, or start a new session.

Don't run both Thunderbirds at once. Once the new one works, `flatpak uninstall org.mozilla.thunderbird_esr` removes the old app.

## Tests

`uv run python -m unittest discover tests` (needs node) runs the real host and add-on code against a fake Thunderbird, and the mail reader against a made-up profile.

The mail index is `~/.cache/thunderbird-mcp/index.sqlite`. Other scripts read its `msgs` table, so add columns but don't rename or remove them.
