---
title: "Topics, pins, and relations"
description: "Give knowledge a stable name, protect memories, and record updates."
---

# Topics, pins, and relations

## Topics

A topic is a named address inside a Space, such as `workshop` or `workshop/tools`. It holds a current summary, called a gist, and the memories attached to it.

```sh
curl -sS "$PESTO_URL/topics" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"namespace_id":"SPACE_ID","slug":"workshop/tools","title":"Workshop tools"}'
```

Attach a memory by sending `topic_slug` with `namespace_id` when you save it. The topic must already exist.

Slugs use lowercase letters and digits, separated by `.`, `_`, `/`, or `-`.

### Update a gist safely

Read the topic with `GET /topics/lookup?namespace_id=SPACE_ID&slug=workshop/tools`. Then write the gist with the revision you read:

```sh
curl -sS -X PUT "$PESTO_URL/topics/lookup/gist" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"namespace_id":"SPACE_ID","slug":"workshop/tools","gist":"Spare goggles are on the blue shelf.","expected_revision":0}'
```

Use `0` for the first gist. If someone else changed it first, the write fails and nothing is saved. Earlier gists are kept.

`POST /topics/lookup/rebuild` rebuilds a gist from the attached memories. By default, dream does not replace a gist you wrote or a pinned topic's gist. Set `allow_dream_overwrite` to allow it.

## Pins

A pinned memory is protected from decay, archiving, and dream.

```sh
curl -sS -X POST "$PESTO_URL/memories/42/pin" -H "X-API-Key: $PESTO_API_KEY"
```

Use `DELETE` on the same path to unpin. Pin a topic with `POST /topics/pin?namespace_id=SPACE_ID&slug=workshop/tools`.

## Relations

Record that one memory updates or disagrees with another:

```sh
curl -sS "$PESTO_URL/relations" \
  -H "X-API-Key: $PESTO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"from_action_id":57,"to_action_id":42,"relation_type":"supersedes"}'
```

`relation_type` is `supersedes` or `contradicts`. Both memories must be in the same Space, or both in Only you. Recording a `supersedes` relation does not archive the older memory. [Delete](receipts-and-undo.md#delete-a-memory) it if you want it out of search.
