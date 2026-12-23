# Five-minute builder onboarding

Pesto is a self-hosted memory server. This path starts a host from the
prebuilt image when that image is published, then stores and recalls one
fictional memory. Docker must already be installed and running. The first
model download is large and can take longer than five minutes on a slow
network. Later starts reuse the cached model.

Join the builders at [litica.org](https://litica.org), on
[Litica's Discord](https://discord.gg/JNWecpmZm), and at the
[monthly events](https://www.meetup.com/litica/).

## 1. Start the host

From a source checkout:

```sh
git clone https://github.com/junobustos/pesto.git
cd pesto
export PESTO_IMAGE=ghcr.io/junobustos/pesto-host:latest
if docker compose pull; then
  docker compose up -d
else
  echo "The published image is not available. Building from source."
  docker compose up --build -d
fi
docker compose exec server python scripts/create_api_key.py local host
```

A source checkout listens on `127.0.0.1:8080`. Copy the printed API key.

On macOS, the release installer is the shorter path once v0.1.1 is
published:

```sh
curl -fsSL https://github.com/junobustos/pesto/releases/download/v0.1.1/install-host.sh | sh
```

That installer listens on `127.0.0.1:18080`. Until v0.1.1 is published,
use the source checkout above, or the v0.1.0 installer, which builds from
source.

## 2. Store and recall one memory

```sh
pesto login http://127.0.0.1:8080
pesto send "The workshop keeps spare goggles on the blue shelf."
pesto search "Where are the spare goggles?"
```

Use port `18080` after the macOS installer. Search without `--namespace`
looks in Only you.

## 3. Optional: run the meetup demo

See [examples/meetup-demo/](examples/meetup-demo/).

## Next

- [README.md](README.md) for install details, Tailscale, and MCP
- [ROADMAP.md](ROADMAP.md)
- [CHANGELOG.md](CHANGELOG.md)
