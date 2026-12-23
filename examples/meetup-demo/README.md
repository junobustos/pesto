# Houston meetup demo kit

A five-minute live demo of Pesto for a presenter or an attendee. Every
note in this kit is fictional. Use a disposable host. Do not point the
scripts at someone else's memory.

Join other builders at [litica.org](https://litica.org), on
[Litica's Discord](https://discord.gg/JNWecpmZm), and at the
[monthly events](https://www.meetup.com/litica/).

## Before the room fills

1. Start a local host. The five-minute path is in
   [QUICKSTART.md](../../QUICKSTART.md). A source checkout listens on
   `127.0.0.1:8080`. The macOS installer listens on `127.0.0.1:18080`.
2. Export the host URL and API key. The scripts also read
   `~/.config/pesto/host-api-key` when that file exists.

```sh
export PESTO_URL=http://127.0.0.1:8080
export PESTO_API_KEY=YOUR_PESTO_API_KEY
```

3. Seed the fictional workspace:

```sh
python3 examples/meetup-demo/seed_demo.py --url "$PESTO_URL"
```

The seed writes Only you notes, two Spaces (`Harbor workshop` and
`Garden plot`), related facts, and two meetup times. It records a
`supersedes` link from 7:00 to 6:30, then soft-deletes the 6:30 note so
search hides it. `POST /relations` writes the link and the receipt. It
does not archive the older note. Processing uses the local model, so the
first seed can take a few minutes.

## Five-minute script

Speak in this order. The walkthrough runs the same steps:

```sh
bash examples/meetup-demo/demo_walkthrough.sh
```

1. **Only you.** Search for the spare demo laptop key. Say that private
   memory stays in Only you, and that a Space search does not return it.
2. **Spaces.** Search `Harbor workshop` for the spare goggles, then
   `Garden plot` for the spare gloves. Same host, separate Spaces.
3. **Receipt.** Search `When does the January meetup start?` in
   `Harbor workshop`. The 7:00 note is in the results. The 6:30 note is
   not. Open the receipt for the 6:30 note. Point at who wrote it, that
   the 7:00 note replaced it, and that it was then soft-deleted.
4. **Undo.** Run undelete on the 6:30 note. Search the meetup time again.
   The 6:30 note is back in search, next to the 7:00 note.
5. **MCP.** Paste the snippet printed at the end of the walkthrough into
   Claude Desktop or Cursor. The agent talks to this local host. There is
   no shared hosted endpoint.

## Ready-to-paste MCP config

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

Use `/mcp/` on port `18080` after the macOS installer.

## If something stalls

- `GET /health` should return `{"status":"ok"}`.
- A queued write is not searchable until the local model finishes.
- Re-running the seed reuses existing Spaces and notes with the same text.
- After the undo step, seed again if you need the 6:30 note hidden for a
  second pass. The seed reuses the same notes, records the supersede
  link, and soft-deletes 6:30 again.
