---
sidebar_position: 3
sidebar_label: Migration Guide
description: A version-by-version guide for moving Redis and Valkey workloads to Dragonfly 2.x, with the three migration patterns and every stop sign.
---

import PageTitle from '@site/src/components/PageTitle';

# Migration Guide

<PageTitle title="Migration Guide | Dragonfly" />

*Migrating to Dragonfly: The Plain-English Guide* is a friendly field guide for moving Redis and Valkey workloads to Dragonfly 2.x. You can also [download it as a PDF](https://info.dragonflydb.io/migrating-to-dragonfly).

## Introduction

:::tip Quick Tip
Look for Quick Tips like this one throughout the guide. Each one gives the short version of a section.
:::

This book shows you how to move a Redis or Valkey workload to Dragonfly 2.x. To be effective, you need to know which versions you run today, and which commands your application sends.

### Who this book is for

- Developers who own an application that uses Redis or Valkey.
- Operators who run the cache or data store and plan the move.
- Team leads who must decide if a workload can move at all.

### How the book is organized

- **Chapters 1 to 3** explain the three migration patterns, the four layers that can differ, and how to audit your source.
- **Chapters 4 to 9** go through each major Redis and Valkey version. Focus on the chapters for your source version.
- **Chapter 10** covers topics for all versions and the cutover checklist.
- **The Quick Reference** lists every stop sign and where to get help. Appendix B describes r2dfly-nifi, a NiFi-based alternative to RedisShake.

### Quick Tips

Quick Tips, marked with the Dragonfly logo, give the short version of a section: a shortcut, or a risk to check. A tip that starts with **Stop** marks a workload with no practical workaround in Dragonfly 2.x.

### A Moving Target

The facts come from the Dragonfly compatibility table, the Dragonfly release notes, and public GitHub issues. Dragonfly verifies its table against Dragonfly v2.2.0 and Redis 8.6.4. "Fully supported" does not mean byte-for-byte identical behavior.

**Dragonfly adds commands in each release, so check the table or reach out to the Dragonfly team if a command is in question.**

## Chapter 1: The three migration patterns

Every migration fits one of three patterns:

| Pattern | What happens | Best for |
| --- | --- | --- |
| **1. Connection swap** | No data moves. You point the application at Dragonfly. The cache fills again from live traffic. | Caches, sessions you can lose, short-lived data |
| **2. Snapshot load** | You save an RDB file on the source with BGSAVE. Dragonfly loads that file at start. | Durable data with an allowed write pause |
| **3. Live replication** | A tool copies the data and then streams each new write. You cut over when the lag is near zero. | Durable data with live writes and no pause |

### Pattern 1: Connection swap

Use this pattern when the application can rebuild the data from another source.

1. Deploy Dragonfly beside the current engine.
2. Run the application tests against Dragonfly.
3. Change the connection string in one service.
4. Watch the hit rate and the error rate.
5. Move the other services one at a time.
6. Stop the old engine after a stable period.

```bash
# before
REDIS_URL=redis://redis-old:6379

# after
REDIS_URL=redis://dragonfly:6379
```

### Pattern 2: Snapshot load

Use this pattern when the data is durable and a short write pause is acceptable.

1. Stop writes to the source.
2. Run BGSAVE on the source.
3. Copy dump.rdb to the Dragonfly data directory.
4. Start Dragonfly with the file name.
5. Compare DBSIZE on both engines.
6. Point the application at Dragonfly.

```bash
redis-cli BGSAVE
redis-cli LASTSAVE

dragonfly --dir /data --dbfilename dump
```

### Pattern 3: Live replication

Use this pattern when the data is durable, writes continue, and the pause must be near zero.

1. Pick a tool: REPLICAOF, RedisShake, or r2dfly (see Appendix B).
2. Start the full copy.
3. Let the tool stream new writes.
4. Watch the lag until it is near zero.
5. Stop writes for a few seconds.
6. Point the application at Dragonfly.

```bash
# Dragonfly as a replica
REPLICAOF redis-src 6379
INFO replication
REPLICAOF NO ONE
```

REPLICAOF needs PSYNC on the source. Many managed services block PSYNC. In that case, use RedisShake scan_reader with ksn set to true, and turn on keyspace notifications on the source with `CONFIG SET notify-keyspace-events AE`.

Dragonfly documents replication from Redis OSS up to version 6.2. It has no partial resync, so every reconnect starts a full copy again. Test REPLICAOF against your exact source version before you rely on it.

### Pick a pattern

| Your situation | Pattern 1 | Pattern 2 | Pattern 3 |
| --- | --- | --- | --- |
| Data can be rebuilt (cache) | Use | Not needed | Not needed |
| Durable data, pause is acceptable | No | Use | Possible |
| Durable data, no pause | No | No | Use |
| Source blocks PSYNC | Use if cache | Use | RedisShake scan_reader with keyspace notifications |
| Source uses module types | Check API | Test load | Test parser |

:::tip Quick Tip
Most teams mix patterns. Move caches with a connection swap. Move durable data with a snapshot load or live replication.
:::

## Chapter 2: The Sticky Bits

A migration can fail at four layers. The pattern you pick decides what to look out for.

| Layer | What it covers | Example |
| --- | --- | --- |
| **Data structures** | The types and their internal encodings | Listpack sets, module types such as JSON or Top-K |
| **Wire protocol** | RESP2 or RESP3, reply shapes, the replication stream | PSYNC |
| **Storage protocol** | The RDB file version, and the byte layout of DUMP payloads | RDB 12, a Top-K DUMP blob |
| **API** | The commands, their options, and their side effects | FCALL, SET IFEQ |

### Which layer affects which pattern

| Layer | 1. Connection swap | 2. Snapshot load | 3. Live replication |
| --- | --- | --- | --- |
| Data structures | New writes must use types that Dragonfly has | Each type in the file must load | Each type must pass the tool parser |
| Wire protocol | Client reply parsing, RESP3, tracking | Client reply parsing after cutover | PSYNC access, stream format, client parsing |
| Storage protocol | No effect | RDB version byte, module blobs | DUMP and RESTORE payloads (scan mode) |
| API | Every command the app sends | Every command the app sends | Every command, plus replayed commands |

You may notice that the API row is the same for all three patterns. That's because the application sends the same commands after cutover, no matter how the data moved.

### Pattern 1 risks: no data moves, but functions can still break

- **Missing commands.** A call to FCALL or OBJECT ENCODING returns an error.
- **Missing options.** SET with IFEQ, or FLUSHALL ASYNC, returns an error.
- **Client caching.** CLIENT TRACKING lacks BCAST, PREFIX and REDIRECT, and works only on RESP3 connections (Dragonfly v1.14 and later).
- **Lua keys.** A script that touches undeclared keys can fail.
- **Cluster clients.** A cluster-aware client needs emulated cluster mode.

:::tip Quick Tip
No data moves in a connection swap, but your application still sends every command. Run the full test suite against Dragonfly before you switch even one service.
:::

### Pattern 2 risks: the file and the gap

- **RDB version.** Dragonfly 2.x loads RDB 5 to 12. From v2.1 it also reads newer files when it knows every key type in them. Test newer files first.
- **Module types.** JSON loads. Other module types may not load. Test each type.
- **Hash field TTLs.** Dragonfly v2.1 and earlier refuse a Redis 7.4 or later file that holds hashes with field TTLs. Use Dragonfly v2.2 or later.
- **Slot info.** Dragonfly drops RDB 12 slot data without a warning. The keys load.
- **Write gap.** Writes after BGSAVE are not in the file.
- **TTL.** Keys with a short TTL can expire during the copy.
- **Load time.** A large file takes time to copy and load. Measure it.

### Pattern 3 risks: the stream

- **PSYNC access.** ElastiCache and other services often block PSYNC.
- **Tool parser.** Older RedisShake builds stop on the ReJSON-RL module type in sync_reader. Newer v4 code falls back to RESTORE with a warning. RedisShake also has no key-type option in `[filter]`: see Chapter 10, "Filter keys by prefix and by type with RedisShake."
- **RESTORE blobs.** A Top-K DUMP payload can fail with Bad data format.
- **KSN limits.** Keyspace events do not report FLUSHALL or FLUSHDB.
- **Source CPU.** SCAN with KSN can raise source CPU sharply under heavy writes. RedisShake's documentation reports a 47% to 91% rise in one test.
- **Topology.** A cluster resize or failover stops the RedisShake run. RedisShake 4.x does not resume. It starts a full copy again.

## Chapter 3: Audit your source first

Know your version and your real command set before you pick a pattern. The following commands are read-only.

1. Read the version with INFO server.
2. List the commands in use with INFO commandstats.
3. List the loaded modules with MODULE LIST.
4. Export the users with ACL LIST.
5. Read the persistence settings with CONFIG GET.
6. Read the RDB header of a recent dump.rdb.

```bash
redis-cli INFO server | grep redis_version
redis-cli INFO commandstats
redis-cli MODULE LIST
redis-cli ACL LIST
head -c 9 dump.rdb
```

**Run the checks in one pass.** The script [`migration_check.py`](https://github.com/dragonflydb/field-engineering/blob/main/r2dfly-nifi/migration_check.py) runs steps 1 to 5 against your source and your Dragonfly target. It reports each gap it finds and names the section of this guide that fixes it. It also suggests a copy tool. The script is read-only: it never writes and never starts replication. It needs Python 3.8 or later and no other packages. It does not read the RDB file, so do step 6 by hand.

```bash
python3 migration_check.py redis://SOURCE_HOST:6379 redis://DRAGONFLY_HOST:6379
```

**Size the target.** Dragonfly needs room for all of your data. Compare the source's `used_memory` (from `INFO memory`) with the target's `maxmemory`, and set Dragonfly's `--maxmemory` flag or Cloud datastore size above it. Dragonfly needs at least 256 MB per thread, and it exits at start-up with less. After a test load, check `used_memory` on Dragonfly, because the same data can use a different amount of memory on each engine.

:::tip Quick Tip
Run INFO commandstats on the source. The real command list is often much shorter than you expect.
:::

### Map your version to its RDB file

The first nine bytes of an RDB file show the version, for example `REDIS0011`. For Redis 8.6 and later, read the header and run a test load before you plan the date. Record the RDB version you find, because it will help with future or repeated migrations.

| Source version | RDB version | Dragonfly 2.x snapshot load |
| --- | --- | --- |
| Redis 2.6 to 3.0 | 6 | Loads |
| Redis 3.2 | 7 | Loads |
| Redis 4.0 | 8 | Loads |
| Redis 5.0 and 6.x | 9 | Loads |
| Redis 7.0 | 10 | Loads |
| Redis 7.2, Valkey 7.2 | 11 | Loads. Listpack sets convert at load. |
| Redis 7.4 | 12 | Loads. Dragonfly drops slot info. Hashes with field TTLs need Dragonfly v2.2. |
| Valkey 8.0 and 8.1 | 11 | Loads |
| Valkey 9.x | See header | Loads from Dragonfly v2.0.0 |
| Redis 8.0 to 8.4 | 12 | Loads. Hashes with field TTLs need Dragonfly v2.2. |
| Redis 8.6 | 13 | Dragonfly v2.0 refuses the file. v2.1 reads it when it knows every key type in it. Test a load. |
| Redis 8.8 | 14 | Same as Redis 8.6. Array keys do not load. Test a load. |


## Chapter 4: Redis 2.6 to 5.0

The core types and RDB files 6 to 9 load into Dragonfly 2.x. There are two areas that will require extra work: modules and RedisGraph.

| Feature | Result in Dragonfly 2.x |
| --- | --- |
| Strings, lists, sets, hashes, sorted sets | Supported |
| HyperLogLog, Geo, bitmaps | Supported. BITOP has AND, OR, XOR, NOT. |
| Streams and consumer groups (5.0) | Supported. Some Redis 8 options are missing. |
| Modules (4.0 and later) | Dragonfly does not support MODULE LOAD. See below. |
| RedisGraph | **STOP.** Unsupported. |

:::tip Quick Tip
On Redis 2.6 to 5.0, a snapshot load is often the simplest path. RDB versions 6 to 9 load into Dragonfly 2.x.
:::

### Example: load a Redis 5.0 snapshot

1. Stop writes at the application.
2. Run BGSAVE and wait for LASTSAVE to change.
3. Copy the file to the Dragonfly host.
4. Start Dragonfly with --dbfilename dump.
5. Compare DBSIZE and sample 10 keys.
6. Start writes against Dragonfly.

```bash
redis-cli -h old BGSAVE
scp old:/var/lib/redis/dump.rdb /data/
dragonfly --dir /data --dbfilename dump
redis-cli -h old DBSIZE
redis-cli -h df DBSIZE
```

Sample keys of each type. Check TTL values with PTTL on both engines.

### Modules: Dragonfly has native versions of some

Dragonfly does not load external modules. It ships its own versions of JSON, search, Bloom, Cuckoo, Top-K and Count-Min Sketch.

| Redis module | Dragonfly 2.x | Workaround |
| --- | --- | --- |
| RedisJSON | Native JSON.* commands | No change. RDB JSON loads from v1.16. |
| RedisBloom: Bloom | BF.* partial. No EXPANSION. | The data cannot be moved. Create new filters and refill them from your source data. |
| RedisBloom: Cuckoo | CF.* mostly. No CF.SCANDUMP. | The data cannot be moved. Create new filters and refill them from your source data. |
| RedisBloom: Count-Min Sketch | CMS.* supported | The data cannot be moved. Create new sketches and refill them from your source data. |
| RedisBloom: Top-K | TOPK.* supported | If RESTORE fails, rebuild each key from TOPK.LIST. r2dfly does this for you. |
| RediSearch | FT.* mostly | Rewrite queries if needed. See Chapter 8. |
| Any other module | MODULE LOAD unsupported | Move the logic to the application. |

:::warning Stop
No tool can move Bloom, Cuckoo or Count-Min Sketch data from Redis to Dragonfly. The commands work, so the application can build new filters and sketches there.
:::

### RedisGraph is not available

:::warning Stop
Dragonfly 2.x has no graph data type. Keep graph workloads on a graph database.
:::

## Chapter 5: Redis 6.x

Redis 6 adds ACL, RESP3 and client-side caching. RDB 9 loads. The new risks are in the wire protocol and the API.

| Feature | Result in Dragonfly 2.x |
| --- | --- |
| ACL users and categories | Supported. Test key patterns. |
| RESP3 with HELLO 3 | Supported. Some reply shapes can differ. |
| CLIENT TRACKING | Partial. No BCAST, PREFIX or REDIRECT. |
| LATENCY commands | Unsupported. Use SLOWLOG and metrics. |
| Threaded I/O config | Not needed. Dragonfly uses all cores. |

### Client-side caching and RESP3

**The gap.** Some clients turn on client-side caching with CLIENT TRACKING. Dragonfly supports CLIENT TRACKING from v1.14, and only on RESP3 connections. It supports the OPTIN, OPTOUT and NOLOOP options, but not BCAST, PREFIX or REDIRECT. A RESP2 client receives its invalidation messages through REDIRECT, so a RESP2 client cannot use client-side caching on Dragonfly. The Go client Rueidis caches in opt-in mode by default, which Dragonfly has supported since 2024. You should still test your client-side caching code.

1. Check the protocol your client uses. Client-side caching on Dragonfly needs RESP3 (`HELLO 3`).
2. Use default or OPTIN tracking. Remove the BCAST, PREFIX and REDIRECT options.
3. If the client must stay on RESP2, turn off client-side caching in the client.
4. Test sorted set replies under RESP3. Redis changed the shape of sorted set replies under RESP3, and some older client libraries had problems with the change.

```go
// rueidis (Go), only for a client that must stay on RESP2
rueidis.ClientOption{
  InitAddress: []string{"df:6379"},
  DisableCache: true,
}
```

:::tip Quick Tip
Client fails at connect? Turn off client-side caching in the client first. Then run the tests again.
:::

### Move ACL users

**The gap.** Earlier Dragonfly docs said an ACL file must not contain key or Pub/Sub patterns. Since v2.1 the ACL page says the file is Redis-compatible and validated at load. The safe path is still to test.

1. Export the users with ACL LIST.
2. Load the file into a test Dragonfly.
3. If the load fails, remove key and channel patterns from the file.
4. Apply those patterns with ACL SETUSER.
5. Check each rule with ACL DRYRUN.

```
ACL SETUSER app ON >pw +@read ~app:*
ACL DRYRUN app GET app:1
ACL DRYRUN app GET other:1
```

Do not assume a pattern applies. A missing key pattern gives a user more access than before.

### Latency monitoring

**The gap.** Dragonfly 2.x does not support LATENCY DOCTOR, LATENCY HISTORY, LATENCY LATEST or the other LATENCY subcommands.

1. Use SLOWLOG GET for slow commands.
2. Use INFO for counters and memory.
3. Scrape the Dragonfly Prometheus metrics.
4. Measure client-side latency in the application.

## Chapter 6: Redis 7.0

Redis 7.0 adds Functions and many new options. RDB 10 loads, but only if it holds no Redis Functions: run FUNCTION FLUSH on the source before BGSAVE. Redis Functions are the largest gap in this version.

| Feature | Result in Dragonfly 2.x |
| --- | --- |
| FUNCTION and FCALL | Unsupported. Rewrite as EVAL. |
| LCS | Unsupported. Compute in the application. |
| COPY with DB | Partial. Use DUMP and RESTORE. |
| FLUSHALL ASYNC | Partial. Use FLUSHALL without ASYNC. |
| SCRIPT KILL, SCRIPT DEBUG | **STOP.** Unsupported. |
| LMPOP, ZMPOP, SINTERCARD | Supported |

### Rewrite Redis Functions as EVAL scripts

**The gap.** Dragonfly 2.x does not support FUNCTION LOAD, FCALL or any FUNCTION subcommand.

1. Copy the body of each function into a Lua script. Replace the function's `keys` and `args` parameters with KEYS and ARGV.
2. Load each script with SCRIPT LOAD.
3. Store the SHA in the application.
4. Replace each FCALL with EVALSHA.
5. Handle NOSCRIPT errors in the application by loading the script again.

```
# Redis 7
FCALL inc_cap 1 counter 100

# Dragonfly
SCRIPT LOAD "<lua body>"
EVALSHA <sha> 1 counter 100
```

Dragonfly saves loaded scripts in its snapshots and loads them again at start. A restart without a snapshot loses them, so the application must handle NOSCRIPT.

### Declare every key a Lua script uses

**The gap.** Dragonfly runs scripts across its shards. By default, a script must declare each key it touches in KEYS. A script that builds key names inside Lua can fail. This applies to every source version.

1. Pass every key in the KEYS array.
2. Do not build key names inside the script.
3. If you cannot change a script, add the allow-undeclared-keys flag.
4. Test each script on Dragonfly before cutover.

```lua
-- risky: key built in Lua
redis.call('GET', 'user:' .. ARGV[1])

-- safe: key passed in
redis.call('GET', KEYS[1])
```

:::tip Quick Tip
Pass every key a script uses in KEYS. Dragonfly runs scripts across its shards, so it must know each key before the script starts.
:::

The allow-undeclared-keys flag lets old scripts run. It can reduce throughput because Dragonfly must lock more of the store.

### Small gaps and their workarounds

| Gap in Dragonfly 2.x | Workaround |
| --- | --- |
| LCS unsupported | GET both strings. Compute the common part in the application. |
| COPY ... DB unsupported | DUMP the key. SELECT the target database. RESTORE the key. |
| FLUSHALL ASYNC, FLUSHDB ASYNC | Use FLUSHALL or FLUSHDB without ASYNC. |
| SCRIPT FLUSH ASYNC or SYNC | Use SCRIPT FLUSH with no option. |
| CLIENT KILL MAXAGE, USER | Use CLIENT LIST. Then kill each client by ID. |
| COMMAND DOCS, GETKEYS | Read command details from the documentation. |

### You cannot stop or debug a running script

:::warning Stop
Dragonfly 2.x has no SCRIPT KILL. Keep scripts short and test them on production-size data.
:::

Runbooks that use SCRIPT KILL to stop a runaway script need a new plan. From v2.1, the `--lua_max_stall_ms` flag aborts a script that blocks its thread for longer than the limit before it writes any data. No command stops a script that has already written.

## Chapter 7: Redis 7.2 and 7.4

RDB 11 and RDB 12 load into Dragonfly 2.x. Most gaps in these versions are small. Redis 7.2 is also the fork point for Valkey, so Valkey 7.2 has the same gaps.

| Feature | Result in Dragonfly 2.x |
| --- | --- |
| Listpack sets (7.2, RDB 11) | Load. Dragonfly converts them at load. |
| Hash field TTL: HEXPIRE (7.4) | Commands supported. Snapshots and RESTORE with field TTLs need Dragonfly v2.2. |
| RDB 12 files (7.4) | Load. Dragonfly drops slot info without a warning. |
| CLIENT NO-EVICT (7.0), NO-TOUCH (7.2) | **STOP.** Unsupported. |
| OBJECT ENCODING | Unsupported. See Chapter 10. |

### Load an RDB 12 file from a cluster

**The gap.** Redis 7.4 writes slot information into RDB 12 files. Dragonfly 2.x reads the file and drops the slot data without logging anything.

1. Save one RDB file from each cluster shard.
2. Load each file into a test Dragonfly.
3. Compare key counts for each shard.

```bash
dragonfly --dir /data --dbfilename shard1
redis-cli -h df DBSIZE
```

:::tip Quick Tip
Dragonfly drops only the cluster metadata in an RDB 12 file. The keys still load.
:::

### CLIENT NO-EVICT and CLIENT NO-TOUCH are not available

**STOP.** Dragonfly 2.x does not support these flags. You cannot protect one client from eviction or keep reads from changing key access time. Remove these calls. Size memory so that eviction does not affect admin clients.

CLIENT REPLY and CLIENT UNBLOCK are also unsupported. CLIENT TRACKINGINFO is supported from v2.1.

## Chapter 8: Redis 8.x

Redis 8 builds JSON, search, Bloom and time series into the server. Dragonfly verifies its compatibility table against Redis 8.6.4, so this chapter reflects the Redis 8.x command surface. Check the RDB file header before you plan a snapshot load.

| Feature | Result in Dragonfly 2.x |
| --- | --- |
| SET IFEQ, IFNE, IFDEQ, IFDNE | Unsupported options. Use a Lua script. |
| BITOP DIFF, ANDOR, ONE | Unsupported. Compose older operators. |
| Stream ACKED, DELREF, KEEPREF | Unsupported. Manage acks in the app. |
| Search options | Partial. Rewrite queries. |
| Time series, T-Digest | **STOP.** Unsupported. |
| DELEX, DIGEST, HGETEX | Supported |

### Replace conditional SET with a Lua script

**The gap.** Dragonfly 2.x does not support SET with IFEQ, IFNE, IFDEQ or IFDNE. This also affects Valkey 8.1 and later.

1. Write a compare-and-set Lua script.
2. Pass the key in KEYS.
3. Pass the expected value and the new value in ARGV.
4. Call the script with EVALSHA.

```lua
local cur = redis.call('GET', KEYS[1])
if cur == ARGV[1] then
  return redis.call('SET', KEYS[1], ARGV[2])
end
return nil
```

:::tip Quick Tip
No SET IFEQ? A five-line Lua script does the same compare-and-set as one atomic step.
:::

WATCH with MULTI and EXEC is another valid workaround.

### Compose the new BITOP operators

**The gap.** Dragonfly 2.x supports BITOP AND, OR, XOR and NOT. It does not support DIFF, ANDOR and ONE.

1. For DIFF, pad each other key to the length of the first key, run NOT on each, then AND.
2. For ANDOR, run OR on the other keys, then AND.
3. For ONE, compute the result in a script or in the application.
4. Remove the temporary keys after use.

```
# DIFF: X and not Y (Y padded to the length of X first)
BITOP NOT tmp Y
BITOP AND out X tmp

# ANDOR: X and (Y or Z)
BITOP OR tmp Y Z
BITOP AND out X tmp
```

### Stream options from Redis 8

**The gap.** Dragonfly 2.x does not support the ACKED, DELREF and KEEPREF options, or XREADGROUP CLAIM. XSETID lacks ENTRIESADDED and MAXDELETEDID. XADD lacks IDMP and IDMPAUTO.

1. Run XACK, then XDEL, in the application.
2. Run XAUTOCLAIM before XREADGROUP to claim idle entries.
3. Use XTRIM with MAXLEN or MINID only.
4. Test consumer group state after migration.

```
XAUTOCLAIM s g c 60000 0-0
XREADGROUP GROUP g c STREAMS s >
XACK s g 1700000000-0
XDEL s 1700000000-0
```

### Search queries: rewrite the missing options

| Missing in Dragonfly 2.x | Workaround |
| --- | --- |
| FT.SEARCH HIGHLIGHT, SUMMARIZE | Return the field. Highlight it in the application. |
| FT.SEARCH GEOFILTER | Index a GEO field. Filter with a GEO query clause. |
| FT.SEARCH INKEYS, INFIELDS | Add a TAG field. Filter on that tag. |
| FT.AGGREGATE WITHCURSOR | Page with LIMIT offset and count. |
| FT.AGGREGATE QUANTILE, STDDEV | Compute the statistic in the application. |
| Auto Suggest (FT.SUG*) | **STOP.** No workaround. |

Test each production query on Dragonfly with the same index definition. Results can rank in a different order.

### Vector sets: use a search index

**The gap.** Redis 8 adds vector set commands such as VADD and VSIM. The Dragonfly 2.x compatibility table does not list these commands.

1. Store each vector in a hash field.
2. Create an FT index with a VECTOR field.
3. Run a KNN query with FT.SEARCH.
4. Compare the top results with the source.

```
FT.CREATE idx ON HASH PREFIX 1 doc:
  SCHEMA v VECTOR FLAT 6
  TYPE FLOAT32 DIM 128
  DISTANCE_METRIC COSINE
```

This workaround changes the data model and the query code. Check the Dragonfly search documentation for the vector options in your release.

### Time series, T-Digest and Auto Suggest are not available

:::warning Stop
Time series, T-Digest and Auto Suggest are not in Dragonfly 2.x. Keep these workloads where they are.
:::

The compatibility table lists these families as TBD and unsupported. Keep these workloads on Redis, or move them to a time-series database. A later release can add them, so check the table before each migration.

## Chapter 9: Valkey 7.2, 8.x and 9.x

Valkey 7.2 matches Redis 7.2. Valkey 8.x and 9.x add commands that the Dragonfly table does not yet list, so test those versions first.

### Valkey 7.2

Valkey 7.2 forked from Redis 7.2.4. Use Chapters 5 to 7 for this version.

| Feature | Result in Dragonfly 2.x |
| --- | --- |
| RDB 11 snapshot | Loads |
| Core types and streams | Supported |
| Functions, LCS, LATENCY | Use the Redis 6.x and 7.0 workarounds. |

AWS ElastiCache and many Linux distributions now run Valkey. Managed services often block PSYNC, so plan for RedisShake scan_reader with KSN.

### Valkey 8.0 and 8.1

**The gap.** Valkey 8.x adds commands that Dragonfly 2.x does not list, such as COMMANDLOG and SET IFEQ. Valkey 8.0 and 8.1 write RDB 11, which Dragonfly loads.

1. Read the RDB header. Run a test load.
2. If the load fails, use RedisShake scan_reader.
3. Replace SET IFEQ with the Lua script from Chapter 8.
4. Replace COMMANDLOG calls with SLOWLOG.

```bash
head -c 9 dump.rdb
redis-cli -h df SLOWLOG GET 10
```

Check each Valkey ACL rule with ACL DRYRUN.

### Valkey 9.x

**The gap.** Dragonfly v2.0.0 adds Valkey 9 RDB loading. Valkey 9 also adds commands such as DELIFEQ that the Dragonfly table does not list.

1. Use Dragonfly v2.0.0 or later for Valkey 9 files.
2. Run a test load and compare key counts.
3. Replace DELIFEQ with a compare-and-remove script.
4. Check hash field TTL commands in your tests.
5. Valkey 9 adds the SAFE option to SHUTDOWN. Dragonfly accepts it and treats it as SAVE.

```lua
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
```

:::tip Quick Tip
Coming from Valkey 9? Use Dragonfly v2.0.0 or later, then run a test load before you plan the date.
:::

## Chapter 10: Topics for every version, and the cutover

Some gaps apply no matter which version you move from. Read this chapter before every cutover.

### Cluster mode clients and tools

**The gap.** Dragonfly 2.x supports CLUSTER INFO, NODES, SHARDS, SLOTS, KEYSLOT and MYID. It does not support slot management commands such as ADDSLOTS, SETSLOT and MEET.

1. For a cluster-aware client, start Dragonfly with emulated cluster mode.
2. Add --lock_on_hashtags if the app uses hash tags.
3. Do not run Redis cluster admin tools against Dragonfly.
4. Remove cluster-only scripts from runbooks.

```bash
dragonfly --cluster_mode=emulated --lock_on_hashtags
```

### No append-only file

**STOP.** Dragonfly 2.x does not support BGREWRITEAOF or WAITAOF. Dragonfly v2.1 adds experimental AOF (`--aof`, off by default). Until you have tested it, use scheduled snapshots and a replica, and accept the snapshot interval as the maximum data loss. Dragonfly supports WAIT for replica acknowledgement.

### Introspection and admin gaps

| Gap in Dragonfly 2.x | Result |
| --- | --- |
| OBJECT ENCODING, FREQ, IDLETIME | **STOP.** No equivalent. Remove code that reads encodings. |
| MEMORY PURGE | Use MEMORY DECOMMIT. |
| SWAPDB | Write the new data set to a new database. Change SELECT in the app. |
| MIGRATE | Use DUMP and RESTORE, or RedisShake. |
| FAILOVER | Promote a replica with REPLICAOF NO ONE. |
| SHUTDOWN ABORT | **STOP.** No equivalent. |

### Known live-migration tool failures

| Error or limit | Workaround |
| --- | --- |
| sync_reader: `unsupported module type: ReJSON-RL` | Older builds only: newer v4 code falls back to RESTORE with a warning. Use scan_reader, or load the RDB file directly into Dragonfly. |
| RESTORE Bad data format (Top-K key) | Block the prefix. Rebuild with TOPK.RESERVE and TOPK.ADD. |
| KSN misses FLUSHALL and FLUSHDB | Block those commands on the source during the run. |
| Multi-key command fails the filter | Use single-key commands during the run. |
| Cluster resize stops the run | Freeze the topology. Start again from zero. |
| ElastiCache blocks CONFIG SET | Set notify-keyspace-events AE in a parameter group. |

### Filter keys by prefix and by type with RedisShake

Some migrations move only part of the keyspace, for example "only `user:` keys that are hashes." RedisShake filters well by key name, but it has **no key-type option in `[filter]`**.

**What works and what does not.** These results come from a test with RedisShake v4.7.0, a Redis 7.0 source and Dragonfly v2.0.2. The goal was "`user:` keys that are hashes."

| Filter configuration | Reader | Result on Dragonfly |
| --- | --- | --- |
| `allow_key_prefix` only | sync | All `user:` keys, of every type. Prefix filtering works. |
| `allow_key_prefix` + `allow_command_group = ["HASH"]` | sync | Snapshot hashes **lost**. Only hashes written during the live phase arrive. |
| `allow_key_prefix` + `allow_command_group = ["HASH"]` | scan | **Nothing copied. No error.** |
| `allow_key_prefix` + `skip_unknown_type` | scan | Correct: only `user:` hashes. |
| `allow_key_prefix` + Lua function that reads the type | sync or scan | Correct: snapshot and live `user:` hashes. |

**Why the command-group filter fails.** A command group describes the command, not the key type. In the snapshot phase of RedisShake v4.7.0, both readers send each key as one `RESTORE` command. `RESTORE` is in the `GENERIC` group, so `allow_command_group = ["HASH"]` rejects every snapshot key. Only keys larger than `target_redis_proto_max_bulk_len` arrive as typed commands such as `HSET`.

:::warning Stop
Never use allow_command_group as a type filter. In the snapshot phase every key is a RESTORE command, so the filter drops your data without an error.
:::

#### Method 1: scan_reader with skip_unknown_type

This scan reader option runs `TYPE` on each key and skips the types you list. It is a block list, so list every type you do not want. The option is in the RedisShake source and the sample `shake.toml`, but not in the filter documentation.

1. Use `scan_reader`. The option does not exist for `sync_reader`.
2. List every unwanted type in `skip_unknown_type`.
3. Keep `allow_key_prefix` for the name rule.
4. Set `ksn = true` if writes continue during the copy.

```toml
[scan_reader]
address = "src:6379"
ksn = true
skip_unknown_type = ["string", "list", "set", "zset", "stream"]

[filter]
allow_key_prefix = ["user:"]
```

In the source code, keys that KSN captures go through the same type check. The test covered only the snapshot phase.

#### Method 2: a Lua function that reads the type

This method works with both readers and both phases. The first byte of a `RESTORE` payload is the RDB type code. For live commands, the function uses `GROUP`.

1. Keep `allow_key_prefix` for the name rule.
2. In the function, read the type byte of each `RESTORE` payload.
3. Pass `GROUP == "HASH"` commands from the live phase.
4. Pass `DEL`, `UNLINK` and the expire commands for the prefix.
5. Compare key counts by prefix and type after a test run.

```toml
[filter]
allow_key_prefix = ["user:"]
function = """
local HASH_RDB = {[4]=true,[9]=true,[13]=true,[16]=true,[24]=true,[25]=true}
if CMD == "RESTORE" then
  if HASH_RDB[string.byte(ARGV[4], 1)] then shake.call(DB, ARGV) end
  return
end
if GROUP == "HASH" or CMD == "DEL" or CMD == "UNLINK"
   or CMD == "EXPIRE" or CMD == "PEXPIRE" or CMD == "PEXPIREAT" then
  shake.call(DB, ARGV)
end
"""
```

**Watch for these limits:**

- **GENERIC live commands.** `DEL`, `EXPIRE` and `RENAME` carry no type. The function above drops `RENAME`, so a renamed hash goes stale. Block renames on the source during the copy, or add a rule.
- **Type codes change by version.** Codes 24 and 25 are the Redis 7.4 hash encodings with field TTLs. Other versions use other codes, so check `src/rdb.h` for yours.
- **Multi-key commands.** A command such as `MSET` must pass the filter for every key, or RedisShake drops the whole command.
- **Missing shake.call.** A branch that does not call `shake.call` drops the command without an error.

#### Impact on each pattern

| Pattern | Impact |
| --- | --- |
| 1. Connection swap | None. No tool copies data. |
| 2. Snapshot load | Dragonfly loads the whole RDB file. To move part of the data, use RedisShake `rdb_reader` with Method 2, or remove unwanted keys after the load. |
| 3. Live replication | Use Method 1 or Method 2. Never use `allow_command_group` alone as a type filter. |

The script [`migration_check.py`](https://github.com/dragonflydb/field-engineering/blob/main/r2dfly-nifi/migration_check.py) assesses the migration path from a source to a target and checks a RedisShake config for these problems. To check RedisShake options, run it with `--shake-config shake.toml`.

**A tool with a real type filter.** [r2dfly-nifi](https://github.com/dragonflydb/field-engineering/tree/main/r2dfly-nifi) filters by prefix and by the real key type, in the copy, the live phase and its reconciler alike. Its December 2026 version also follows the replication stream, resumes after a restart, and checks when it is safe to cut over. Read [Appendix B](#appendix-b) to choose between it and RedisShake.

### Cutover checklist

Complete each step in order. Do not start a step until the last step passes.

1. Run the full test suite against Dragonfly.
2. Check each ACL user with ACL DRYRUN.
3. Load all Lua scripts with SCRIPT LOAD.
4. Check that the migration lag is near zero.
5. Compare DBSIZE and sample keys of each type.
6. If clients use client-side caching, switch all caching clients of a keyspace at the same time, or turn caching off during the switch. Invalidation messages do not cross engines, so a client that still reads the old engine keeps stale values.
7. Switch one service. Watch errors for one hour.
8. Switch the other services.
9. Keep the source running until you trust the result. Dragonfly cannot be a replication master for Redis, so keep the source current with a reverse sync from r2dfly's reconcile mode or RedisShake.

## Appendix A: Quick Reference

Each of the following items has no practical workaround inside Dragonfly 2.x. Keep the affected workload on its current engine, or change the application design.

| Stop sign | Affects |
| --- | --- |
| RedisGraph | Redis 4.0 and later |
| Time series, T-Digest, Auto Suggest | Redis Stack on Redis 6.x and 7.x, Redis 8.x |
| SCRIPT KILL (2.6 and later), SCRIPT DEBUG (3.2 and later) | Those Redis versions |
| CLIENT NO-EVICT, NO-TOUCH | Redis 7.0 and later, and 7.2 and later |
| AOF: BGREWRITEAOF, WAITAOF | All versions. Dragonfly v2.1 has experimental AOF of its own. |
| OBJECT ENCODING, FREQ, IDLETIME | All versions |
| Redis cluster slot admin tools | All cluster versions |
| Bloom, Cuckoo and Count-Min Sketch data. The commands work, but no tool can move the data. | Redis Stack on Redis 6.x and 7.x, Redis 8.x |
| Array keys. Dragonfly v2.2 has no array type. | Redis 8.8 and later |
| SHUTDOWN ABORT | Redis 7.0 and later |

### Where to get help

| Resource | Link |
| --- | --- |
| Compatibility table | [dragonflydb.io/docs/command-reference/compatibility](https://www.dragonflydb.io/docs/command-reference/compatibility) |
| Server flags | [dragonflydb.io/docs/managing-dragonfly/flags](https://www.dragonflydb.io/docs/managing-dragonfly/flags) |
| Release notes | [github.com/dragonflydb/dragonfly/releases](https://github.com/dragonflydb/dragonfly/releases) |
| Community Slack | [Join the Dragonfly community Slack](https://join.slack.com/t/dragonflycommunityhq/shared_invite/zt-4ftpylx50-SQZ0g0CD2lJMvi0EsqPNbQ) |
| Community forum | [dragonfly.discourse.group](https://dragonfly.discourse.group/) |
| Contact form | [dragonflydb.io/contact](https://www.dragonflydb.io/contact) |
| RedisShake | [github.com/tair-opensource/RedisShake](https://github.com/tair-opensource/RedisShake) |

:::tip Quick Tip
Read the compatibility table again before each migration. Dragonfly adds commands in each release.
:::

## Appendix B: r2dfly-nifi, a NiFi alternative to RedisShake {#appendix-b}

[r2dfly-nifi](https://github.com/dragonflydb/field-engineering/tree/main/r2dfly-nifi) is an open-source migration tool (Apache 2.0 license since December 2026) from Redis, Valkey or Dragonfly to Dragonfly. It runs as custom processors inside [Apache NiFi](https://nifi.apache.org/). Scripts drive it from one TOML file or from command-line options, so you do not build the NiFi flow by hand.

This appendix describes r2dfly-nifi release r2dfly-A-016 (12 December 2026).

| Area | December 2026 |
| --- | --- |
| Live change source | Keyspace notifications (default), the replication stream (`--live-source replication`), or reconcile passes |
| Live-phase filters | The same prefix and real-type filters as the copy |
| JSON and Top-K changes during the live phase | Copied |
| Renamed keys during the live phase | Old name removed |
| Source that blocks CONFIG GET | Warns and continues |
| How keys are written | RESTORE where a start-up probe shows the target takes that type and encoding, typed commands otherwise |
| Stream pending entries and consumers | Kept |
| Hash field TTLs | Kept, at one-second precision. Dragonfly reads a field TTL back one second high, for example 3601 for a 3600-second TTL. |
| Source load on a standalone source | One SCAN per source shard, optional replica reads, self-throttling |
| Cluster failover or resharding | Followed (with the replication live source) |
| Gaps no stream reports (FLUSHALL, dropped events) | Found and repaired by a reconciler |
| Cutover | A safe-to-switch check, a final full reconcile, and a reverse sync for rollback |
| RedisShake configs | `import-shake.sh` translates a `shake.toml` |
| Running without a NiFi server | One-time copy on NiFi's Stateless engine |
| Files | RDB and AOF input, JSON-lines and RESP output |
| Binary key names and values | Copied byte for byte |

### How r2dfly moves data

**The copy.** r2dfly scans each source shard once and saves its position, so a restart continues where it stopped. A start-up probe tests each data type against the target. Types that pass are copied with `DUMP` and `RESTORE`. Other types use typed commands. JSON and Top-K keys are rebuilt from their values. A key that cannot be copied gets a dead-letter record with the reason, and the run continues.

**The live phase.** Pick one change source:

- `keyspace` (default) follows keyspace notifications. The source needs `notify-keyspace-events AE`.
- `replication` connects as a replica with `PSYNC`. It resumes with a partial resync after a restart, and it follows a cluster through failovers, resharding and new shards. The source must accept `PSYNC` from NiFi.
- `reconcile` uses only reconcile passes. This is the rollback path, with Dragonfly as the source.

In every mode, r2dfly copies the current value of each changed key. It does not replay each command.

**The reconciler.** It compares source and target key by key, and copies every difference. A sudden drop in the source key count (a `FLUSHALL` or `FLUSHDB`) starts a full pass.

**Cutover.** `cutover.sh` reports LAGGING, NOT_SAFE, UNREVIEWED or SAFE. With `--writes-stopped`, it waits for the flow to drain and runs full reconcile passes until one finds no difference.

```bash
scripts/continuous-migration.sh \
  --source-connection-string redis://source-host:6379 \
  --target-connection-string rediss://default:password@target-host:6385 \
  --live-source replication

scripts/cutover.sh                    # wait for the live phase to catch up
scripts/cutover.sh --writes-stopped   # after you stop application writes
```

### Measured against RedisShake

A simple performance-focused comparison of both tools migrating data from Redis 7.4 to Dragonfly 2.0.2 on one machine with 8 CPUs and 12 GB of memory:

| Dataset | RedisShake sync_reader | RedisShake scan_reader | r2dfly |
| --- | --- | --- | --- |
| 10 million strings | 63,700 keys/s | 20,900 keys/s | 38,300 keys/s |
| 1 million hashes | 77,900 keys/s | 21,200 keys/s | 37,100 keys/s |
| 10,000 lists of 1,000 elements (seconds, lower is better) | 5.1 s | 1.3 s | under 1 s |
| Catch-up after 60 s of mixed writes | 1,075 s | not tested | 328 s |

For a one-time copy of many small keys, RedisShake sync_reader is about 1.7-2.1X faster. r2dfly is about 1.8X faster than RedisShake scan_reader, which reads the same way. For large values and for catch-up after a write burst, r2dfly is faster, because it copies each changed key once instead of every command.

### Where r2dfly is ahead

- **A migration that must keep running until cutover.** It resumes after a crash, follows a cluster through failovers and resharding, repairs what a change stream missed, and tells you when it is safe to switch.
- **Module keys into Dragonfly.** In the project's side-by-side test, RedisShake stopped at the first rejected Top-K or Bloom `RESTORE`. r2dfly rebuilt Top-K, copied the other keys, and dead-lettered each Bloom key with its reason.
- **Type filters.** Prefix and real-type filters apply to the copy, the live phase and the reconciler alike. RedisShake has no type filter (see Chapter 10).
- **Catch-up throughput and large values,** as measured above.
- **Cutover and rollback,** which RedisShake does not have.
- **Data that is not in Redis:** JDBC databases, Kafka, files and MongoDB. You connect these sources in the NiFi flow yourself.

### Where RedisShake is still ahead

- **Raw throughput for a one-time copy of many small keys** (sync_reader).
- **Fine-grained key selection.** RedisShake filters by suffix, regex, slot and a Lua hook. r2dfly filters by prefix and type. Its Groovy hook can drop other keys, but the reconciler then keeps reporting them, so the cutover check cannot pass.
- **ElastiCache with PSYNC.** r2dfly does not support the renamed PSYNC command that AWS provides on request. On ElastiCache, use the keyspace live source with notifications set in the parameter group.
- **Operation.** RedisShake is one binary and one config file. r2dfly needs a NiFi deployment, except for a headless one-time copy. The single-command container image is not done yet.
- **Maturity.** The r2dfly copy is field-tested. The other parts are tested in integration and on scratch deployments.

### Limits to know before you start

- **Bloom, Cuckoo and Count-Min Sketch keys from Redis cannot reach Dragonfly** with any tool. Dragonfly rejects RedisBloom dump payloads, and a Bloom filter does not keep its items. r2dfly dead-letters each one with the reason.
- **Redis 8 array keys cannot reach Dragonfly,** because Dragonfly v2.2 has no array type. r2dfly dead-letters each one with the reason.
- **The reconciler removes target keys that the source does not have,** by default. That is how a source `FLUSHALL` reaches the target. If the target holds data of its own, use `--reconcile-spare-target-keys` with a mode such as `ALL_KEYS`.
- **Top-K counts can differ** slightly when items collide, because, as a probabilistic data type, Dragonfly's Top-K sometimes counts differently from RedisBloom's.
- **Dragonfly v2.1 and v2.2 can lose a Top-K key** while r2dfly rebuilds it. r2dfly retries the key once, then dead-letters it with the reason.
- **Dragonfly 2.0.2 rejects DUMP payloads from Redis 8 and Valkey 9,** and Dragonfly v2.1 and earlier reject Redis 7.4 hashes with field TTLs. r2dfly copies these keys with typed commands instead. Dragonfly v2.2 accepts RESTORE for hashes with field TTLs.
- **A headless copy does not resume after a crash,** and it exits if it runs out of memory. Use `simple-migration.sh` on a NiFi server for large copies. A headless copy also does not copy search indexes, and it warns before the copy starts when the source has them.
- **With keyspace notifications, a dropped connection loses changes** until the reconciler repairs them. A sample pass finds part of the gap. A full pass finds all of it.
- **A pending stream entry whose stream entry was deleted cannot be copied,** because XCLAIM ignores it.

### Pick a tool

| Your situation | Use |
| --- | --- |
| Fastest one-time copy of many small core-type keys | RedisShake sync_reader |
| Migration that keeps running until cutover | r2dfly with `continuous-migration.sh` |
| Cluster that may fail over or reshard during the sync | r2dfly with `--live-source replication` |
| Filter by key type | r2dfly |
| Filter by suffix, regex or slot | RedisShake |
| JSON, Top-K or search indexes on the source | r2dfly |
| Very large source, a restart must not start from zero | r2dfly |
| Rollback path after cutover | r2dfly reverse sync |
| ElastiCache source | Either tool, with keyspace notifications |
| Data from a SQL database, Kafka or MongoDB | r2dfly |
| One-time copy with no NiFi server | RedisShake, or `headless-migration.sh` |

### Move from RedisShake to r2dfly

1. Translate your RedisShake config: `scripts/import-shake.sh shake.toml -o migrate.toml`.
2. Read every warning. The importer turns `allow_command_group` and `skip_unknown_type` into real type filters, and lists Lua functions it cannot translate.
3. Run a one-time copy into a test target with `simple-migration.sh`.
4. Check the dead-letter records and compare key counts by prefix and type.
5. Run `continuous-migration.sh` against the real target.
6. Run `cutover.sh` until it reports SAFE, then switch the application.

:::tip Quick Tip
Fastest one-time copy of many small keys? RedisShake. A migration that must keep running, survive restarts, and tell you when it is safe to cut over? r2dfly.
:::

The assessment script [`migration_check.py`](https://github.com/dragonflydb/field-engineering/blob/main/r2dfly-nifi/migration_check.py) suggests a migration tool for your source, with the reasons for each tool, the items to act on before cutover, and the r2dfly limits that apply. Its r2dfly facts match this appendix.
