# Quickstart demo

A five-minute product demo of Pesto on a local host. Run this against a disposable local host, not a live workspace.

Join other builders at [litica.org](https://litica.org) and on
[Litica's Discord](https://discord.gg/JNWecpmZm).

## Setup

1. Start a local host. The five-minute path is in
   the [quickstart](https://litica.org/pesto/docs/quickstart). A source checkout
   listens on `127.0.0.1:8080`. The host installer listens on
   `127.0.0.1:18080`.
2. Export the host URL and API key. The scripts also read
   `~/.config/pesto/host-api-key` when that file exists.

```sh
export PESTO_URL=http://127.0.0.1:8080
export PESTO_API_KEY=YOUR_PESTO_API_KEY
```

3. Seed the sample workspace:

```sh
python3 examples/quickstart-demo/seed_demo.py --url "$PESTO_URL"
```

The seed writes an Only you note, two Spaces (`Harbor workshop` and
`Garden plot`), related facts, and two workshop start times. It records a
`supersedes` link from 7:00 to 6:30, then soft-deletes the 6:30 note so
search hides it. `POST /relations` writes the link and the receipt. It
does not archive the older note. Processing uses the local model, so the
first seed can take a few minutes.

## Run the demo

```sh
bash examples/quickstart-demo/demo_walkthrough.sh
```

The walkthrough covers:

1. **Only you.** Search for the spare laptop key. Private memory stays in
   Only you. A Space search does not return it.
2. **Spaces.** Search `Harbor workshop` for the spare goggles, then
   `Garden plot` for the spare gloves. Same host, separate Spaces.
3. **Receipt.** Search `When does the Thursday workshop start?` in
   `Harbor workshop`. The 7:00 note is in the results. The 6:30 note is
   not. Open the receipt for the 6:30 note: who wrote it, that the 7:00
   note replaced it, and that it was then soft-deleted.
4. **Undo.** Call undelete on the 6:30 note. Search the workshop time
   again. The 6:30 note is back in search, next to the 7:00 note.
5. **MCP.** Use the snippet printed at the end of the walkthrough in
   Claude Desktop or Cursor. The agent talks to this local host.

## MCP config

```json
{
  "mcpServers": {
    "pesto": {
      "url": "http://127.0.0.1:8080/mcp/",
      "headers": {
        "X-API-Key": "YOUR_PESTO_API_KEY"
      }
    }
  }
}
```

Use `/mcp/` on port `18080` after the host installer.

## If a step stalls

- `GET /health` should return `{"status":"ok"}`.
- A queued write is not searchable until the local model finishes.
- Re-running the seed reuses existing Spaces and notes with the same text.
- After the undo step, seed again if you need the 6:30 note hidden for a
  second pass. The seed reuses the same notes, records the supersede
  link, and soft-deletes 6:30 again.
