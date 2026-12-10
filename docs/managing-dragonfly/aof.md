---
description: "Per-shard append-only file (AOF) persistence in Dragonfly: how to enable it, the files it writes, startup and replay, checkpoints, durability, replication, and monitoring."
sidebar_position: 3
---

# Append Only File (AOF)

Append Only File (AOF) captures every write operation received by the server.
Upon server restart, these operations are replayed to reconstruct the original dataset.

AOF is disabled by default and enabled with the `--aof` flag.
Snapshots remain the default persistence method: see [Saving Backups](./backups.md) and the [snapshotting design](./snapshotting.md).
This page describes AOF as of Dragonfly v2.2. For what changed since v2.1, see [Upgrading Dragonfly](./upgrading.md#upgrading-to-v22).

## Differences from Valkey AOF

Dragonfly's AOF works differently from [Valkey AOF](https://valkey.io/topics/persistence/):

- Each shard writes its own log, in Dragonfly's binary format rather than the Redis protocol.
  Dragonfly cannot load Valkey or Redis AOF files, and their tools cannot read Dragonfly's logs.
  To move data from Valkey or Redis, use [an RDB snapshot](../migrating-to-dragonfly/01-from-redis-instance/00-snapshot-and-restore.md) instead.
- AOF can only be enabled at startup, with `--aof`. There is no `appendonly` or `appendfsync` setting.
- There is no fsync policy: written data is flushed to disk once per second.
- The log is kept short by [checkpoints](#checkpoints), not by a rewrite: a snapshot becomes the new base of the log, and the log before it is deleted.
  `BGREWRITEAOF` and `WAITAOF` are unknown commands.

## Enabling AOF

Start Dragonfly with `--aof`:

```bash
./dragonfly --aof --dir=/var/lib/dragonfly
```

Without `--dir`, the files are written to the working directory.
Each shard writes its own log. The shard count is [`--num_shards`](./flags.md#--num_shards) if set,
otherwise the number of threads, which [`--proactor_threads`](./flags.md#--proactor_threads) sets.
It can change between restarts: see [Later Starts](#later-starts).

With Docker, Dragonfly also needs a seccomp profile that allows io_uring:

```bash
docker run -p 6379:6379 --ulimit memlock=-1 --security-opt seccomp=unconfined \
  -v dragonfly-data:/data \
  docker.dragonflydb.io/dragonflydb/dragonfly --aof
```

The working directory of the image is `/data`, so the AOF files go to the `dragonfly-data` volume.
Docker's default seccomp profile blocks io_uring.
Without `--security-opt seccomp=unconfined`, Dragonfly switches to epoll and exits
(in this and the following log excerpts, timestamps, thread ids, offsets, sizes and LSNs vary):

```text
W20261209 15:44:30.551086     6 dfly_main.cc:581] Check if io_uring is disabled via /proc/sys/kernel/io_uring_disabled. Switching to epoll.
E20261209 15:44:30.554335     6 server_family.cc:1029] --aof needs io_uring
```

Instead of `unconfined`, you can pass a custom seccomp profile:
Docker's default profile with the `io_uring_setup`, `io_uring_enter` and `io_uring_register` system calls added to the allowed ones.

### Requirements

AOF runs only on Linux. Dragonfly checks the following at startup and exits with the error shown if a requirement is not met:

| Requirement | Startup error |
| --- | --- |
| io_uring: Linux kernel 5.10 or newer, io_uring not disabled or blocked by seccomp, enough locked memory, no [`--force_epoll`](./flags.md#--force_epoll) | `--aof needs io_uring` |
| A local [`--dir`](./flags.md#--dir): `s3://`, `gs://` and Azure Blob paths are not supported | `--aof needs a local --dir` |
| [`--hz`](./flags.md#--hz) greater than `0`, because the heartbeat writes the log | `--aof needs --hz > 0, the heartbeat seals AOF blocks` |
| No [`--replicaof`](./flags.md#--replicaof): send `REPLICAOF` after the start instead, see [Replication](#replication) | `--aof does not support --replicaof, send REPLICAOF once the server is up` |
| No [`--cluster_mode=yes`](./flags.md#--cluster_mode). The emulated cluster mode works | `--aof does not support --cluster_mode=yes` |
| Snapshots in Dragonfly format: no [`--df_snapshot_format=false`](./flags.md#--df_snapshot_format) | `--aof supports only DFS snapshots.` |
| A `{timestamp}` in [`--dbfilename`](./backups.md#the-dbfilename-flag), as in the default `dump-{timestamp}`, or an empty `--dbfilename` | `--aof needs {timestamp} in the snapshot file name, so saves never overwrite the base` |
| A `--dbfilename` that does not start with `appendonly` | `--aof reserves the appendonly prefix for its own files` |
| No [`--experimental_cascaded_partial_sync`](./flags.md#--experimental_cascaded_partial_sync) | `--aof does not support --experimental_cascaded_partial_sync, it resets journal LSNs` |

At runtime, the AOF flags cannot be changed:

```shell
dragonfly> CONFIG SET aof true
(error) ERR Unknown option or number of arguments for CONFIG SET - 'aof'
dragonfly> CONFIG GET aof*
(empty array)
```

### Flags

- **`--aof`**: If true, each shard logs its writes to an append-only file in `--dir`. Default: `false`.
- **`--aof_max_buffered_bytes`**: Per shard, the amount of logged data not yet written to disk above which the shard blocks until writes complete. Default: `64MiB`.
  Do not set it below `8kb`, the size of a log block.
- **`--aof_rewrite_percentage`**: An automatic [checkpoint](#checkpoints) runs once the log reaches this percentage of the base size and is at least `--aof_rewrite_min_size`.
  `0` disables automatic checkpoints. Default: `100`.
- **`--aof_rewrite_min_size`**: The log size below which no automatic checkpoint runs. Default: `64MiB`.

## Files in `--dir`

With two shards, `--dir` contains these files after the first start:

```text
appendonly-0-0.aof
appendonly-0-1.aof
appendonly-1-0.aof
appendonly-1-1.aof
appendonly.manifest
```

- `appendonly.manifest` records the base snapshot, the shard count and where each shard's log starts.
  It is protected by a checksum. A damaged manifest stops startup with `failed to read the AOF manifest: invalid AOF manifest`.
- `appendonly-<shard>-<seq>.aof` are the log segments of each shard.
  Every start and every checkpoint continues the log in a new segment, and while Dragonfly runs, each shard keeps its next, still empty segment ready.
  A clean shutdown deletes the empty segment. After a crash, it stays.
- `appendonly-base-<n>-summary.dfs` and one `appendonly-base-<n>-<NNNN>.dfs` per shard are the base snapshot of checkpoint `<n>`, if Dragonfly started that checkpoint itself.
  Dragonfly deletes them once a later checkpoint replaces the base.
- `*.discarded` files are segments that crash recovery set aside. Dragonfly never reads them, and the next checkpoint deletes them.
- The base can also be a snapshot that Dragonfly adopted at the first start or that a save wrote. Dragonfly never deletes these snapshots.

## Startup

While Dragonfly loads the base and replays the log, it accepts connections and answers most commands, reads and writes included, with a `LOADING` error:

```shell
dragonfly> GET key:1
(error) LOADING Dragonfly is loading the dataset in memory
```

[`INFO persistence`](../command-reference/server-management/info.md) is answered and reports `loading:1` until the data is restored.
Configure startup and liveness probes to allow for the restore time.

### First Start

When `--dir` has no AOF manifest, Dragonfly starts a new log:

- If `--dir` has a snapshot that matches [`--dbfilename`](./backups.md#the-dbfilename-flag) (for the default `dump-{timestamp}`, the newest one),
  Dragonfly loads it and uses the file in place as the base of the log. Without a snapshot, the log starts from an empty dataset.
- The base must be in Dragonfly format. An RDB file stops startup with `--aof adopts only DFS dumps for now, found /data/dump-2026-12-09T15:48:41.rdb`.
  To start from an RDB file, start Dragonfly once without `--aof` so that it loads the file,
  run [`SAVE DF`](../command-reference/server-management/save.md), and stop it with `SHUTDOWN NOSAVE`,
  so that the newest snapshot is the one in Dragonfly format. Then start it with `--aof`.
- If `--dir` contains AOF segments but no manifest, Dragonfly does not start: `AOF files in /data but no manifest, e.g. /data/appendonly-0-0.aof`.

### Later Starts

On later starts, Dragonfly does not look for snapshots by `--dbfilename`. Instead, it:

1. Loads the base named in the manifest. If the file is gone, startup stops with `the AOF base /data/dump-2026-12-09T15:48:43-summary.dfs is missing`.
2. Replays each shard's log on top of the base, all shards in parallel.
3. Continues each shard's log in a new segment.

The shard count can differ from the one the log was written with, for example after a change of `--proactor_threads`.
Dragonfly then replays the old logs into the new shards and takes a [checkpoint](#checkpoints) before it serves clients, so that every shard starts a new log:

```text
I20261209 15:46:36.949630    11 server_family.cc:1335] AOF replayed 4 chains into 2 shards; a checkpoint replaces them before serving
I20261209 15:46:36.972478    11 server_family.cc:1137] AOF checkpoint 1 committed, base appendonly-base-1-summary.dfs
```

## Checkpoints

A checkpoint makes a snapshot the new base of the log.
Once the snapshot is written, Dragonfly records it in the manifest and deletes the log segments that the snapshot covers.
The next start loads the new base and replays only the log written after it.

### Automatic Checkpoints

Once per second, Dragonfly compares the size of the log with a threshold:
`--aof_rewrite_percentage` percent of the size of the base, and at least `--aof_rewrite_min_size`.
With the defaults, a checkpoint runs when the log is at least 64 MiB and at least as large as the base.
When the log reaches the threshold, Dragonfly writes a snapshot named `appendonly-base-<n>` to `--dir` and makes it the base:

```text
I20261209 15:45:53.247025    12 server_family.cc:2267] AOF log reached 327247 bytes, trigger 204800: taking a checkpoint
I20261209 15:45:53.287767    12 server_family.cc:1137] AOF checkpoint 1 committed, base appendonly-base-1-summary.dfs
```

`--aof_rewrite_percentage=0` disables automatic checkpoints.

### Snapshots as Checkpoints

A snapshot that [`SAVE`](../command-reference/server-management/save.md), [`BGSAVE`](../command-reference/server-management/bgsave.md)
or [`--snapshot_cron`](./backups.md#the-snapshot_cron-flag) writes to `--dir` becomes the base of the log as well:

```text
I20261209 15:46:00.342943    12 server_family.cc:1137] AOF checkpoint 1 committed, base dump-2026-12-09T15:46:00-summary.dfs
```

- The snapshot must be in Dragonfly format and have a `{timestamp}` in its file name, so that a save never overwrites the base:

  ```shell
  dragonfly> SAVE RDB
  (error) ERR Operation not supported: --aof supports only DFS snapshots.
  dragonfly> SAVE DF fixed-name
  (error) ERR Operation not supported: --aof needs {timestamp} in the snapshot file name, so saves never overwrite the base
  ```

- A snapshot saved to cloud storage does not become the base.
- Dragonfly does not delete the snapshots that saves write. Do not delete or move the one that is the current base:
  its file name is the `aof_base_file` field of `INFO persistence`, and it is also in `appendonly.manifest`.
- With `--aof`, Dragonfly writes no snapshot on shutdown, not even with `SHUTDOWN SAVE`: the log already holds the data.

## Durability

Replies do not wait for the disk:

- Each shard collects its log records in blocks of up to 8 KB and writes a block when it is full or at the next heartbeat:
  every 10 ms with the default `--hz` of `100` (every `1000 / hz` milliseconds).
- Once per second, each shard flushes what it has written with `fdatasync`.

A crash of the Dragonfly process loses the records that have not reached the file yet:
up to one heartbeat interval of writes, plus any blocks still queued for the disk, which `--aof_max_buffered_bytes` limits per shard.
A crash of the machine or a power loss can also lose about the last second of written data.
A clean shutdown, with `SIGTERM` or [`SHUTDOWN`](../command-reference/server-management/shutdown.md), writes and syncs every logged record before Dragonfly exits.

## Crash Recovery

After a crash, the end of a shard's log can be missing or damaged.
At startup, Dragonfly replays each shard's log up to its last valid block, cuts off the rest, and logs:

```text
W20261209 15:46:43.943375    11 aof_chain_reader.cc:280] AOF shard 0: damaged tail of 5326 bytes after lsn 3
W20261209 15:46:43.943384    11 execution_state.cc:93] ReportError: AOF log ends with a damaged tail
```

Damage is never skipped: everything after the first damaged block of a shard is dropped, and the later segments of that shard are renamed to `*.discarded`.

## Replication

An instance that runs with `--aof` can be a master or a replica. A master needs no extra configuration.

A replica cannot be started with `--replicaof`. Start it with `--aof` and send [`REPLICAOF`](../command-reference/server-management/replicaof.md):

```shell
dragonfly> REPLICAOF 10.0.0.2 6379
OK
```

- The full sync replaces the dataset, so the replica stops appending to its log, and `INFO persistence` reports `aof_state:rebasing`.
- When the full sync is complete, the replica takes a [checkpoint](#checkpoints) and deletes the old log.
  Once the checkpoint is written, `aof_state` is `active` again.
- From the start of that checkpoint, the replica logs the changes that it receives from the master.

```text
I20261209 15:56:49.979686    12 replica.cc:773] full sync finished in 298 ms
I20261209 15:56:49.979751    12 server_family.cc:2239] Taking the AOF checkpoint after the full sync
I20261209 15:57:05.334555    12 server_family.cc:1137] AOF checkpoint 1 committed, base appendonly-base-1-summary.dfs
```

After a restart, the instance restores its data from the AOF and runs as a master: send `REPLICAOF` again to make it a replica.
`REPLICAOF` with a master's address is also accepted while the instance still restores its data. It cancels the restore and starts the full sync.
If the instance stopped while `aof_state` was `rebasing`, it starts with an empty dataset, and `aof_state` stays `rebasing`
until a full sync completes or `REPLICAOF NO ONE` is sent, and the checkpoint after it is written.

A promotion with `REPLICAOF NO ONE` or [`REPLTAKEOVER`](../command-reference/server-management/repltakeover.md) keeps the AOF: the new master continues its log.

## Monitoring

With `--aof`, [`INFO persistence`](../command-reference/server-management/info.md) reports the state of the AOF:

```text
aof_enabled:1
aof_state:active
aof_rewrite_in_progress:0
aof_last_bgrewrite_status:ok
aof_last_write_status:ok
aof_current_size:122515
aof_base_size:0
aof_base_file:
aof_rewrite_trigger_size:67108864
aof_checkpoint_failures:0
aof_buffered_bytes:0,0
aof_unsynced_bytes:0,0
aof_throttle_usec:0,0
aof_fsync_count:1,1
aof_fsync_usec_total:5642,4804
aof_delayed_fsync:0,0
```

| Field | Meaning |
| --- | --- |
| `aof_enabled` | `1` with `--aof`, otherwise `0`. Without `--aof`, the other fields are absent |
| `aof_state` | `active`, or `rebasing` while a full sync replaces the dataset and until the checkpoint after it is written. While the state is `rebasing`, nothing is appended to the log until that checkpoint starts |
| `aof_rewrite_in_progress` | `1` while a checkpoint is being written |
| `aof_last_bgrewrite_status` | `ok` or `err`: the result of the last checkpoint |
| `aof_last_write_status` | `ok`, or `err` after a write or an `fdatasync` of the log failed, until a checkpoint replaces the failed segment |
| `aof_current_size` | Size of the log in bytes, all shards together |
| `aof_base_size` | Size of the base snapshot in bytes |
| `aof_base_file` | File name of the base snapshot, empty if the log has no base |
| `aof_rewrite_trigger_size` | Log size in bytes at which the next automatic checkpoint runs |
| `aof_checkpoint_failures` | Number of checkpoints that failed in a row |
| `aof_buffered_bytes` | Per shard: logged bytes not yet written to the file |
| `aof_unsynced_bytes` | Per shard: written bytes not yet flushed with `fdatasync` |
| `aof_throttle_usec` | Per shard: total time in microseconds that the shard was blocked by `--aof_max_buffered_bytes` |
| `aof_fsync_count` | Per shard: number of completed `fdatasync` calls |
| `aof_fsync_usec_total` | Per shard: total duration of these calls in microseconds |
| `aof_delayed_fsync` | Per shard: number of periodic `fdatasync` calls that were due while the previous one was still running |

The per-shard fields list one value for each shard, in shard order.
The Prometheus endpoint exports no AOF metrics. AOF messages appear in the server log.

If you have any thoughts or suggestions about AOF, we encourage you to join the conversation on our [Slack community](https://join.slack.com/t/dragonflycommunityhq/shared_invite/zt-4ftpylx50-SQZ0g0CD2lJMvi0EsqPNbQ).
