---
sidebar_position: 1
description: Termalin
---

# Termalin

## Introduction

[Termalin](https://termal.in) is a desktop SSH client for Windows, macOS, and Linux with a built-in [database client](https://termal.in/database-client/). It is closed source; the desktop app is free. The database client browses keys, runs commands, and edits values on Redis-compatible servers, and it can reach a server that listens only on a private network through one of your SSH hosts.

Dragonfly speaks the Redis protocol, so Termalin connects to it with its **Redis** engine. No Dragonfly-specific settings are needed.

## TL;DR

Run Dragonfly with its port published on your own computer, then add a **Data** entry in Termalin with the **Redis** engine, pointed at `localhost` and port `6379`.

```sh
docker run -p 127.0.0.1:6379:6379 --ulimit memlock=-1 docker.dragonflydb.io/dragonflydb/dragonfly:latest
```

## Running Termalin with Dragonfly

### 1. Start Dragonfly

```sh
docker run -p 127.0.0.1:6379:6379 --ulimit memlock=-1 docker.dragonflydb.io/dragonflydb/dragonfly:latest
```

This makes Dragonfly reachable only from your own computer. Set a password with `--requirepass` before you open the port to other machines.

See [Getting Started](../getting-started/docker.md) for other installation options.

### 2. Install Termalin

Download Termalin from [termal.in](https://termal.in) or the [releases page](https://github.com/termalinapp/termalin/releases).

### 3. Create a connection

1. In Termalin, open **Add a server** and select **Data** as the type.
1. Under **Engine**, select **Redis**.
1. Fill in the host (`localhost`) and port (`6379`) of your Dragonfly instance.
1. If Dragonfly runs with `--requirepass`, enter the password. Leave the username empty to use the `default` user.
1. For an instance with TLS, set **TLS** to **Require**. The other two options connect without TLS.
1. If the instance isn't reachable from your computer, pick a saved SSH host under **Connect through**.
1. Click **Add**, then open the new entry.

## What you can do

- **Browse keys.** Keys are grouped by the text before the first `:`. The key list shows each key's type, TTL, and a preview: the value of a string, or the number of items in a hash, list, set, or sorted set.
- **Run commands.** Type a single command, such as `HGETALL cart:1` or `ZREVRANGE board 0 -1 WITHSCORES`, and the reply is shown as a table.
- **Edit keys.** Add or delete keys, and change string values and TTLs in the list. Termalin shows the exact command and runs it after you confirm.
- **Switch logical databases.** `db0` is always listed, along with every other database that holds keys.

## Limitations

- TLS connections and connections through an SSH host have not been tested with Dragonfly yet.
- The key list runs `KEYS` with a pattern, so avoid opening it on a production instance with a very large keyspace. The groups are counted with `SCAN` and cover about the first 5,000 keys.
- Editing a string value in the list sends a plain `SET`, which removes the key's TTL. Set the TTL again after the edit.
- Hashes, lists, sets, sorted sets, and streams are changed with commands, not in the list.
- Arguments with spaces need double quotes. Single quotes are not treated as quotes.

## Useful Resources

- Termalin [Homepage](https://termal.in), [database client](https://termal.in/database-client/), and [releases](https://github.com/termalinapp/termalin/releases).
