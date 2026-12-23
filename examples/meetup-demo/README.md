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
`Garden plot`), related facts, and one superseded meetup time. Processing
uses the local model, so the first seed can take a few minutes.

## Five-minute script

Speak in this order. The walkthrough runs the same steps:

```sh
bash examples/meetup-demo/demo_walkthrough.sh
```

1. **Only you.** Search for the spare demo laptop key. Say that private
   memory stays in Only you, and that a Space search does not return it.
2. **Spaces.** Search `Harbor workshop` for the spare goggles, then
   `Garden plot` for the spare gloves. Same host, separate Spaces.
3. **Receipt.** Open the receipt for the earlier meetup time. Point at
   who wrote the note and that a later note superseded it.
4. **Undo.** Reverse the supersede. Search the meetup time again. The
   older note is back in search. The newer note stays, because it may
   still be true.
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
- After the undo step, seed again if you need the superseded pair back
  for a second pass. The seed records a new supersede link.
