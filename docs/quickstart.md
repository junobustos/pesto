---
title: "Quickstart"
description: "Store one memory and search for it."
---

# Quickstart

[Install Pesto](install.md) first. This page uses the installer address, `http://127.0.0.1:18080`.

## 1. Set your key

```sh
export PESTO_URL=http://127.0.0.1:18080
export PESTO_API_KEY="$(cat ~/.config/pesto/host-api-key)"
```

On Windows PowerShell:

```powershell
$env:PESTO_URL = "http://127.0.0.1:18080"
$env:PESTO_API_KEY = (Get-Content "$HOME\.config\pesto\host-api-key").Trim()
```

## 2. Store a memory

```sh
curl -sS "$PESTO_URL/memories" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"content":"The Harbor workshop keeps spare goggles on the blue shelf."}'
```

Pesto answers `{"queued":true}`. The local model processes the note in the background.

## 3. Search for it

```sh
curl -sS -G "$PESTO_URL/memories/search" \
  -H "X-API-Key: $PESTO_API_KEY" \
  --data-urlencode "query=Where are the spare goggles?"
```

Each result has an `id` and `text`. If the list is empty, wait a moment and search again. A note is searchable after processing finishes.

Without a Space, notes go to [Only you](spaces.md#only-you).

## On Windows

```powershell
$headers = @{ "X-API-Key" = $env:PESTO_API_KEY }
$body = @{ content = "The Harbor workshop keeps spare goggles on the blue shelf." } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$env:PESTO_URL/memories" -Headers $headers -ContentType "application/json" -Body $body
Invoke-RestMethod -Uri "$env:PESTO_URL/memories/search?query=Where%20are%20the%20spare%20goggles%3F" -Headers $headers
```

## With the CLI

```sh
pesto login http://127.0.0.1:18080
pesto send "The Harbor workshop keeps spare goggles on the blue shelf."
pesto search "Where are the spare goggles?"
```

`pesto login` asks for the API key and saves it in the OS keychain.

## In a browser

Open [http://127.0.0.1:18080/playground/](http://127.0.0.1:18080/playground/) and paste your key.

## Next

- [Connect an agent](connect-agents.md)
- [Create a Space](spaces.md)
- [Try the sample workspace](../examples/quickstart-demo/README.md)
