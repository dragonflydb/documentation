---
description: "Breaking changes and required actions when upgrading Dragonfly to v2.2 or v2.1: removed flags, ACL changes, new defaults, changed replies and snapshot compatibility."
sidebar_position: 11
---

# Upgrading Dragonfly

This page lists, for each release, the changes that can stop an existing deployment from starting or change how it behaves, and what to do about each one.
If you skip releases, read every section between your current version and the target version.
New features and bug fixes are listed in the [release notes](https://github.com/dragonflydb/dragonfly/releases).

## Upgrading to v2.2

In this section, v2.1 means the v2.1.0 release.

### Removed and retired flags {#v22-removed-and-retired-flags}

v2.2 removes five flags and retires two. Check the command line, flagfiles and `DFLY_` environment variables of every instance before you upgrade.

| Flag | Effect on the command line or in a flagfile | What to do |
|---|---|---|
| `--jwt_validate` | Startup fails | Use [`--auth_validate`](./flags.md#--auth_validate). The request that Dragonfly sends to the agent changed as well: see [External authentication](#external-authentication). |
| `--jwt_validate_url` | Startup fails | Use [`--auth_validate_url`](./flags.md#--auth_validate_url). |
| `--jwt_validate_timeout_ms` | Startup fails | Use [`--auth_validate_timeout_ms`](./flags.md#--auth_validate_timeout_ms). |
| `--disable_scope_based_mem_track` | Startup fails | Remove the flag. Scope-based memory metrics are now collected only with [`--enable_scope_based_mem_track`](./flags.md#--enable_scope_based_mem_track). |
| `--gcs_dry_upload` | Startup fails | Remove the flag. |
| `--migrate_connections` | Ignored, logs an error | Remove the flag. Dragonfly no longer moves a connection to another thread on its own. |
| `--pipeline_queue_limit` | Ignored, logs an error | Remove the flag. Queued pipeline requests are limited by their memory only, with [`--pipeline_buffer_limit`](./flags.md#--pipeline_buffer_limit). |

On the command line or in a flagfile, the first five flags make Dragonfly exit with code 1 and print errors such as:

```text
ERROR: Unknown command line flag 'jwt_validate'. Did you mean: auth_validate ?
ERROR: Unknown command line flag 'gcs_dry_upload'
```

The two retired flags are still accepted but have no effect. Each one logs an error at startup, for example:

```text
ERROR: Accessing retired flag 'pipeline_queue_limit'
```

Set as `DFLY_` environment variables, all seven flags make Dragonfly abort at startup:

```text
unknown environment variable DFLY_pipeline_queue_limit
```

Remove all seven flags from the command lines, flagfiles and `DFLY_` environment variables of your Docker, Docker Compose and Kubernetes configurations before you upgrade.
`pipeline_queue_limit` is also no longer a `CONFIG` parameter: `CONFIG GET pipeline_queue_limit` returns an empty array, and `CONFIG SET pipeline_queue_limit` returns `ERR Unknown option or number of arguments for CONFIG SET - 'pipeline_queue_limit'`.

### Changed flag defaults {#v22-changed-flag-defaults}

- [`--replica_delete_expired`](./flags.md#--replica_delete_expired) is now `false` (was `true`): a replica no longer deletes expired keys when clients read them, because a lagging replica could delete a key whose TTL the master had already extended.
  Reads on the replica still do not return expired keys, but the keys stay in its memory, and in `DBSIZE` and `INFO keyspace`, until the deletion arrives from the master.
  See [Expired Key Deletion on Replicas](./replication.md#expired-key-deletion-on-replicas).
- Scope-based memory metrics are no longer collected by default. v2.1 collected them unless `--disable_scope_based_mem_track` was set; v2.2 collects them only with [`--enable_scope_based_mem_track`](./flags.md#--enable_scope_based_mem_track).
  Without the flag, the `dragonfly_type_attributed_memory_bytes` metric reports `0` for every type. `dragonfly_type_used_memory` and `INFO memory` are not affected.

To keep the v2.1 behavior, set `--replica_delete_expired=true` or `--enable_scope_based_mem_track=true`.

v2.2 also turns off transparent huge pages (THP) for its own process at startup. To keep them on, start Dragonfly with the environment variable `MIMALLOC_ALLOW_THP=1`.

### External authentication

`--auth_validate`, `--auth_validate_url` and `--auth_validate_timeout_ms` replace the `--jwt_validate*` flags. Apart from the names, two things changed:

- The body of the request to the agent is `{"username": "<user>", "password": "<password>"}`. v2.1 sent `{"token": "<password>"}`.
  `username` is the user name given to `AUTH` or `HELLO ... AUTH`, and `default` when `AUTH` has one argument. Update the agent to read the credential from the `password` field.
- With `--auth_validate` set and no `http://` URL in `--auth_validate_url`, every `AUTH` fails. v2.1 fell back to the local passwords in this case.

See [External Authentication](./acl.md#external-authentication).

### ACL categories and rules {#v22-acl-categories-and-rules}

The [ACL categories](./acl-categories.md) of 17 `FT.*` commands changed, so users defined with categories can lose or gain access to search commands.
Before you upgrade, load your users into a v2.2 test instance and check the commands each user needs with [`ACL DRYRUN`](../command-reference/acl/dryrun.md).

- `FT.SEARCH`, `FT.AGGREGATE`, `FT.HYBRID` and `FT.PROFILE` gained `@read` and lost `@slow`.
- `FT.CREATE`, `FT.ALTER`, `FT.SYNUPDATE`, `FT.ALIASADD`, `FT.ALIASUPDATE` and `FT.ALIASDEL` lost `@write` and `@slow`. They are now only in `@ft_search`.
- `FT.INFO` and `FT.SYNDUMP` lost `@slow`. They are now only in `@ft_search`.
- `FT.CONFIG` lost `@dangerous` and `@slow`. It is now `@admin, @ft_search`.
- `FT.DROPINDEX` and `FT.TAGVALS` gained `@dangerous`, and `FT.TAGVALS` also gained `@read`.
- `FT._LIST` gained `@admin`, and `FT._DEBUG` gained `@admin` and `@dangerous`.

As a result:

- A user defined as `+@all -@dangerous` can no longer run `FT.DROPINDEX` or `FT.TAGVALS`, and can now run `FT.CONFIG`.
- A user defined as `+@all -@admin` can no longer run `FT._LIST`.
- A user defined as `+@all -@write` can now run `FT.CREATE`, `FT.ALTER`, `FT.SYNUPDATE` and `FT.ALIASADD`, and a user defined as `-@all +@write` can no longer run them.
- A user defined as `-@all +@read` can now run `FT.SEARCH`, `FT.AGGREGATE` and `FT.TAGVALS`.
- `+@slow` no longer allows `FT.SEARCH`, `FT.AGGREGATE`, `FT.CREATE`, `FT.ALTER`, `FT.INFO`, `FT.CONFIG`, `FT.SYNUPDATE` or `FT.ALIASADD`. Add `+@ft_search` or name the commands.

```shell
dragonfly> ACL SETUSER ops ~* +@all -@dangerous
OK
dragonfly> ACL DRYRUN ops FT.DROPINDEX idx
"This user has no permissions to run the 'FT.DROPINDEX' command"
dragonfly> ACL DRYRUN ops FT.CONFIG GET *
OK
dragonfly> ACL DELUSER ops
(integer) 1
```

Two more rules changed:

- `AUTH`, `HELLO`, `QUIT` and `RESET` are no longer checked against the command rules of a user, and `ACL DRYRUN` reports `OK` for them.
  In v2.1, a connection whose user had no rule for these commands, such as `-@all +get +set`, got `NOPERM` when it sent `AUTH` or `HELLO` again.
- A user that is limited to one database with `$<db>` can no longer run `FLUSHALL`, which empties all databases. `FLUSHDB` is still allowed.

### ACL key permissions {#v22-acl-key-permissions}

`FT.*` commands are now checked against the [key patterns](./acl.md#key-permissions) of the user. v2.1 checked only the command rules.
A user can use an index only when its key patterns cover every key prefix of the index:

- Commands that read an index, such as `FT.SEARCH`, `FT.AGGREGATE`, `FT.PROFILE`, `FT.TAGVALS`, `FT.INFO` and `FT.SYNDUMP`, need read access: `~tenant_a:*` or `%R~tenant_a:*` for an index created with `PREFIX 1 tenant_a:`.
- `FT.CREATE`, `FT.ALTER`, `FT.DROPINDEX`, `FT.SYNUPDATE` and the alias commands need read and write access from one pattern: `~tenant_a:*` or `%RW~tenant_a:*`.
- An index with several prefixes needs a pattern for each of them.
- An index created without `PREFIX` covers all keys and needs `~*`.

Otherwise, the command returns a `NOPERM` error. `ACL DRYRUN` does not report it, because it does not look at the index:

```shell
dragonfly> FT.CREATE idx_b ON HASH PREFIX 1 tenant_b: SCHEMA title TEXT
OK
dragonfly> ACL SETUSER tenant_a ON >secret ~tenant_a:* +@all
OK
dragonfly> AUTH tenant_a secret
OK
dragonfly> FT.SEARCH idx_b hello
(error) NOPERM User does not have the required permissions to query the index
```

[`SORT`](../command-reference/generic/sort.md) and `SORT_RO` with a `BY` pattern or a `GET` option now need read access to all keys, `~*` or `%R~*`, because these options read keys whose names are built from the sorted elements.
Without it, the command returns `NOPERM <user> has no ACL permissions`. `BY nosort` and other `BY` arguments without `*` are not affected.

### Changed replies

The replies of the following commands changed, most of them to match Valkey. Check clients and scripts that depend on the old form.

With RESP2 and RESP3:

| Command | v2.1 | v2.2 |
|---|---|---|
| `ACL WHOAMI` | `"User is default"` | `"default"` |
| `CLIENT GETNAME` on a connection without a name | The connection id, such as `"2"` | Null |
| `CLIENT LIST`, `CLIENT INFO` | `name=<id>` for a connection without a name, and a `flags` field only when a flag is set | An empty `name=`, and `flags=N` when no flag is set. A connection that is closing has the flag `A` (`t` in v2.1), `t` marks a connection with `CLIENT TRACKING` enabled, and `a` is no longer reported |
| `CLIENT KILL <ip:port>` | `1` or `0` | `OK`, or `ERR No such client` |
| `CLIENT KILL ID <id>` and `CLIENT KILL ADDR <ip:port>` that match the calling connection | Closes it | `0`. The calling connection is skipped unless `SKIPME no` is given |
| `ZRANDMEMBER key` | An array with one member | The member as a bulk string |
| `XPENDING key group` | The number of pending entries of each consumer as an integer | The same number as a bulk string |
| `XREADGROUP`, for a pending entry that was deleted from the stream | An empty array in place of the fields | Null in place of the fields |
| `SORT ... GET pattern`, for a key or a hash field that does not exist | An empty string | Null |
| `GEODIST`, and the distances of `GEORADIUS`, `GEORADIUSBYMEMBER` and `GEOSEARCH` with `WITHDIST` | Full precision, such as `"166274.15156960036"` | Four decimal places: `"166274.1516"` |
| `GEORADIUS`, `GEORADIUSBYMEMBER` and `GEOSEARCH` with `WITHHASH` | The hash as a bulk string, or as a double with RESP3 | The hash as an integer |
| `INCRBYFLOAT`, `HINCRBYFLOAT` | `"0.30000000000000004"` after `0.1` is added three times | `"0.3"` |
| `EXPIREAT`, `PEXPIREAT` with a time more than `2^28 - 1` seconds (about 8.5 years) ahead | `ERR expiry is out of range` | `1`. The expiration is capped at `2^28 - 1` seconds, as with `EXPIRE` |
| `GETEX` with an expiration above the same limit | Null, and no expiration is set | The value. The expiration is capped in the same way |
| `BF.INFO` with a selector, such as `BF.INFO key CAPACITY` | An integer | An array with one integer, or a map with one entry with RESP3 |
| `BF.INFO`, `CF.INFO`, `CMS.INFO`, `TOPK.INFO` | Property names as bulk strings | Property names as simple strings |

With RESP3 only:

| Command | v2.1 | v2.2 |
|---|---|---|
| `ZPOPMIN key`, `ZPOPMAX key` | `[[member, score]]` | `[member, score]` |
| `ZDIFF` without `WITHSCORES` | An array of one-element arrays | A flat array of members |
| `ZUNION`, `ZINTER` with `WITHSCORES` | A flat array of members and scores | An array of `[member, score]` pairs |
| `SRANDMEMBER key count` | A set | An array |
| `INCRBYFLOAT`, `HINCRBYFLOAT`, `GEODIST` and the `WITHDIST` distances | A double | A bulk string |
| `CLIENT INFO` | A bulk string | A verbatim string |
| `BF.ADD`, `BF.MADD`, `BF.EXISTS`, `BF.MEXISTS`, `CF.ADD`, `CF.ADDNX`, `CF.INSERT`, `CF.EXISTS`, `CF.MEXISTS`, `CF.DEL`, `TOPK.QUERY` | Integers `1` and `0` | Booleans |
| `BF.INFO`, `CF.INFO`, `CMS.INFO`, `TOPK.INFO` | A flat array | A map |
| `JSON.ARRLEN`, `JSON.ARRAPPEND`, `JSON.ARRINDEX`, `JSON.ARRINSERT`, `JSON.ARRPOP`, `JSON.ARRTRIM`, `JSON.OBJLEN`, `JSON.OBJKEYS`, `JSON.STRLEN`, `JSON.STRAPPEND`, `JSON.TOGGLE`, `JSON.DEBUG FIELDS`, `JSON.DEBUG MEMORY` with a legacy path such as `.a` | An array with one element | The element itself |
| `JSON.NUMINCRBY`, `JSON.NUMMULTBY` | One number | An array with one entry for each match, null for a value that is not a number |
| `JSON.TYPE` with a path that matches several values | `[["integer"], ["string"]]` | `[["integer", "string"]]` |
| `FT.*` commands | Arrays | Maps: see [Search](#v22-search) |

v2.2 computes `INCRBYFLOAT` and `HINCRBYFLOAT` with higher precision than v2.1 and returns the result as a string to Lua scripts as well: convert it with `tonumber()` where a script needs a number.

`RESET` now clears the connection name. v2.1 kept it.

### Pub/Sub

Shard channels are now separate from regular channels, as in Valkey:

- `SPUBLISH` delivers only to clients that used `SSUBSCRIBE`, and `PUBLISH` delivers only to clients that used `SUBSCRIBE` or `PSUBSCRIBE`.
  v2.1 delivered every message to all three kinds of subscribers. Make sure that publishers and subscribers of a channel use the same kind.
- `PUBSUB NUMSUB` counts only `SUBSCRIBE` subscribers. v2.1 also counted pattern and shard subscribers.
  For shard channels, use `PUBSUB SHARDCHANNELS` and `PUBSUB SHARDNUMSUB`, which now also work outside cluster mode.
- The subscription count in the replies to `SSUBSCRIBE` and `SUNSUBSCRIBE` counts only shard channels, and the count in the replies to the other subscription commands no longer includes them.
- `UNSUBSCRIBE` without arguments no longer removes shard subscriptions. `SUNSUBSCRIBE` replies with `sunsubscribe` messages; v2.1 replied with `unsubscribe`.

### Lua scripts

- The library tables, such as `string`, `math`, `table` and `redis`, and the table of global variables are read-only.
  A script that assigns to them, for example `string.trim = ...`, `math.pi = 3` or `KEYS = {...}`, fails. v2.1 accepted these assignments and kept the changed libraries for later scripts.
  Local variables, and the elements of `KEYS` and `ARGV`, can still be changed.

  ```shell
  dragonfly> EVAL "math.pi = 3 return 1" 0
  (error) ERR Error running script (call to 6d18c501844bd2c129e8045d983cbfe74a4f35e2): @user_script:1: user_script:1: Attempt to modify a readonly table
  ```

- `cjson.decode` and `cjson.encode` accept at most 50 levels of nesting.
- The line numbers in script errors start at 1: a failure on the first line is reported as `user_script:1`, where v2.1 reported `user_script:2`.

### Search {#v22-search}

With RESP3, the replies of the search commands are maps:

- [`FT.SEARCH`](../command-reference/search/ft.search.md) and [`FT.AGGREGATE`](../command-reference/search/ft.aggregate.md) return a map with `attributes`, `format`, `results`, `total_results` and `warning`.
  Each entry of `results` is a map with the fields of the document or row in `extra_attributes`. An `FT.SEARCH` entry also has the document `id` and, when requested, `score`, `payload` and `sortkey`. Field values are strings; v2.1 returned numeric fields as doubles.
- [`FT.INFO`](../command-reference/search/ft.info.md), `FT.SYNDUMP` and `FT.CONFIG HELP` return maps, `FT._LIST` returns a set, and `FT.PROFILE` returns a map with `Results` and `Profile`.
- Each result of [`FT.HYBRID`](../command-reference/search/ft.hybrid.md) is a map, and `execution_time` is a double.

RESP2 replies keep their layout, except that `FT.CONFIG GET` returns one `[name, value]` array for each parameter. v2.1 returned a flat array.

With both protocols:

- `FT.INFO` reports the integer parameters of an attribute, such as `blocksize`, `dim` and `M`, as integers. v2.1 reported them as strings.
- Without `RETURN`, `FT.SEARCH` returns the fields of a hash as they are stored. v2.1 returned `NUMERIC` fields in a normalized form, for example `10.5` for a field stored as `10.50`.
- Numbers that are read from the index or computed, such as a `NUMERIC` attribute listed in `RETURN`, a value in an `FT.AGGREGATE` row or a vector distance, have up to 12 significant digits: `1701210030.12` for a field that stores `1701210030.123456`. v2.1 returned up to 17 significant digits.
- With `SORTBY`, a document that `FT.SEARCH` returns in full also includes the sort attribute under its attribute name, for example `price` next to `$` for a JSON document. v2.1 did not add it.
- `WITHPAYLOADS` adds a payload entry, which is always null, after each document id. v2.1 ignored the option.
- `FT.AGGREGATE` leaves a field named in `LOAD` or `SORTBY` out of the row of a document that does not have it. v2.1 returned a missing `SORTABLE` field with a null value.
- `FT.AGGREGATE` returns `ERR <index>: no such index`, `ERR Invalid field: <field>` or `ERR Wrong access type for field: <field>` for an unknown index, an unknown field or a condition that does not fit the field type, where v2.1 returned an empty result.
  `FT.HYBRID` returns the two field errors for its `SEARCH` query and its `FILTER` expression, where v2.1 treated such a clause as matching no documents.
- An optional clause that names an unknown field, such as `~@field:value`, returns `ERR Invalid field: <field>`. v2.1 ignored the clause.
- A query for an empty string, `@field:""` or `@field:{""}`, returns an error unless the field is declared with `INDEXEMPTY`. v2.1 returned no documents.

A `TAG` field of a JSON index now keeps a string as one tag unless the field is declared with `SEPARATOR`. v2.1 split it at commas.
Hash indexes still split at commas by default.
If your queries rely on the split, create the index with `SEPARATOR ","`:

```shell
dragonfly> JSON.SET doc:1 $ '{"colors":"red,green"}'
OK
dragonfly> FT.CREATE idx ON JSON PREFIX 1 doc: SCHEMA $.colors AS colors TAG
OK
dragonfly> FT.SEARCH idx '@colors:{red}' NOCONTENT
1) (integer) 0
dragonfly> FT.CREATE idx2 ON JSON PREFIX 1 doc: SCHEMA $.colors AS colors TAG SEPARATOR ","
OK
dragonfly> FT.SEARCH idx2 '@colors:{red}' NOCONTENT
1) (integer) 1
2) "doc:1"
```

The search commands are also subject to new ACL checks: see [ACL categories and rules](#v22-acl-categories-and-rules) and [ACL key permissions](#v22-acl-key-permissions).

### Cluster mode

With `--cluster_mode=yes`, `SORT` rejects a `BY` or `GET` pattern that can form keys in another slot than the sorted key:

```text
ERR BY option of SORT denied in Cluster mode when keys formed by the pattern may be in different slots.
```

Give the pattern the hash tag of the sorted key, as in `SORT {user}:list BY {user}:weight_*`. v2.1 ran such commands.

### HTTP API and Memcached

- The [HTTP API](./using-http.md) no longer runs commands that need a connection which stays open: the blocking commands, such as `BLPOP`, `BRPOP`, `BZPOPMIN`, `XREAD`, `XREADGROUP` and `WAIT`, the subscribe and unsubscribe commands, `MONITOR`, `CLIENT TRACKING` and `DFLY`.
  The reply is `{"error": "This command is not supported over the HTTP API"}`.
- A Memcached command line can hold at most as many tokens as [`--max_multi_bulk_len`](./flags.md#--max_multi_bulk_len) allows, 65536 by default, so one `get` can name up to 65535 keys.
  A longer line is answered with `CLIENT_ERROR bad command line format`, and the connection is closed. Raise the flag if your clients send larger multi-key requests.

### Replication

A v2.2 replica can follow a v2.1 master, and a v2.1 replica can follow a v2.2 master. [`REPLTAKEOVER`](../command-reference/server-management/repltakeover.md) works in both directions.

The default of `--replica_delete_expired` changed: see [Changed flag defaults](#v22-changed-flag-defaults).

### Snapshots and persistence {#v22-snapshots-and-persistence}

Snapshots in Dragonfly format, `SAVE RDB` files and `DUMP` payloads are compatible in both directions: v2.2 loads those written by v2.1, and v2.1 loads those written by v2.2.

If you run v2.1 with `--aof`, v2.2 opens the AOF directory that v2.1 wrote. Check the following before you upgrade:

- v2.2 does not start with `--aof` together with a non-empty [`--dbfilename`](./backups.md#the-dbfilename-flag) that has no `{timestamp}` or that starts with `appendonly`, with `--df_snapshot_format=false`, or with `--cluster_mode=yes`. v2.1 accepted these combinations.
  The errors are listed in [Requirements](./aof.md#requirements).
- While v2.2 restores the data, it answers commands with a `LOADING` error. v2.1 did not answer commands until the restore was complete.
- v2.2 takes checkpoints automatically: it writes a snapshot named `appendonly-base-<n>` to `--dir` and deletes the log that the snapshot covers. Plan disk space for this snapshot. See [Checkpoints](./aof.md#checkpoints).
- An instance that runs with `--aof` can now become a replica with `REPLICAOF`. See [Replication](./aof.md#replication).

## Upgrading to v2.1

In this section, v2.0 means the v2.0.x releases.

### License

Starting with v2.1, Dragonfly is released as Dragonfly Enterprise under the Dragonfly Source-Available License (DSAL) instead of the Business Source License 1.1 (BSL 1.1).
Releases before v2.1 remain under BSL 1.1.
Production use is free up to an aggregate of 100 vCPUs; beyond that, a commercial license is required, which you can get by signing up at [dragonflydb.cloud](https://dragonflydb.cloud/signup).
Review the new terms before you upgrade. See [License](../about/license.md).

### Removed and retired flags

v2.1 removes two flags and retires six. Check the command line, flagfiles and `DFLY_` environment variables of every instance before you upgrade.

| Flag | Effect on the command line or in a flagfile | What to do |
|---|---|---|
| `--proactor_irq_cpus` | Startup fails | Use `--proactor_tail_cpus` with the same CPU list. It pins the listed CPUs to the highest proactor thread indices, as `--proactor_irq_cpus` did. |
| `--proactor_busy_poll_usec` | Startup fails | Remove the flag. [`--shard_thread_busy_polling_usec`](./flags.md#--shard_thread_busy_polling_usec) still overrides busy polling for shard threads. |
| `--tiered_max_pending_stash_bytes` | Ignored, logs an error | Use `--tiered_max_pending_bytes`, which counts both reads and writes. The old value is not carried over. |
| `--s3_sign_payload` | Ignored, logs an error | Remove the flag. S3 snapshot uploads always use an unsigned payload. |
| `--s3_use_helio_client` | Ignored, logs an error | Remove the flag. Dragonfly always uses its native S3 client. |
| `--mget_dedup_keys` | Ignored, logs an error | Remove the flag. |
| `--experimental_flat_json` | Ignored, logs an error | Remove the flag. |
| `--disable_json_defragmentation` | Ignored, logs an error | Remove the flag. |

On the command line or in a flagfile, the first two flags make Dragonfly exit with code 1 and print errors such as:

```text
ERROR: Unknown command line flag 'proactor_irq_cpus'. Did you mean: proactor_tail_cpus ?
ERROR: Unknown command line flag 'proactor_busy_poll_usec'
```

The six retired flags are still accepted but have no effect. Each one logs an error at startup, for example:

```text
ERROR: Accessing retired flag 'mget_dedup_keys'
```

Set as `DFLY_` environment variables, all eight flags make Dragonfly abort at startup:

```text
unknown environment variable DFLY_proactor_irq_cpus
```

Remove all eight flags from the command lines, flagfiles and `DFLY_` environment variables of your Docker, Docker Compose and Kubernetes configurations before you upgrade.
The current flags are described in [Server Configuration Flags](./flags.md).

### Changed flag defaults

- [`--enable_resp_io_loop_v2`](./flags.md#--enable_resp_io_loop_v2) is now `true` (was `false`): RESP connections use the event-driven IoLoopV2.
- [`--use_oah_set`](./flags.md#--use_oah_set) is now `true` (was `false`): set values are stored in OAHSet instead of StringSet.
- `--disable_scope_based_mem_track` is now `false` (was `true`): scope-based memory metrics are collected.

To keep the v2.0 behavior, set the old value explicitly, for example `--enable_resp_io_loop_v2=false`.

[`--list_compress_dict_threshold`](./flags.md#--list_compress_dict_threshold) is deprecated.
It still works when `--list_compress_policy` is not set, but Dragonfly logs a deprecation warning.
Replace `--list_compress_dict_threshold=N` with `--list_compress_policy=min_size=N`.

### ACL categories and rules

v2.1 aligns ACL categories with Valkey, so users defined for v2.0 can lose or gain access to commands.
Before you upgrade, load your users into a v2.1 test instance and check the commands each user needs with [`ACL DRYRUN`](../command-reference/acl/dryrun.md).

The administrative subcommands of `CLIENT` and `MEMORY` now have their own categories:

- `CLIENT KILL`, `CLIENT LIST`, `CLIENT MIGRATE`, `CLIENT PAUSE` and `CLIENT UNPAUSE`: `@admin, @connection, @dangerous, @slow`.
- `MEMORY ARENA`, `MEMORY DECOMMIT`, `MEMORY DEFRAGMENT`, `MEMORY DEFRAGMENT-SEGMENTS` and `MEMORY TRACK`: `@admin, @dangerous, @slow`.

Users whose rules remove `@admin` or `@dangerous`, such as `+@all -@dangerous`, can no longer run these subcommands, and `+@connection -@admin` no longer allows the `CLIENT` ones.
Other subcommands, such as `CLIENT GETNAME` and `MEMORY USAGE`, keep the categories of their parent command, and `+client` and `+memory` still allow every subcommand.

```shell
dragonfly> ACL SETUSER ops ~* +@all -@dangerous
OK
dragonfly> ACL DRYRUN ops CLIENT LIST
"This user has no permissions to run the 'CLIENT LIST' command"
dragonfly> ACL DRYRUN ops CLIENT GETNAME
OK
dragonfly> ACL DELUSER ops
(integer) 1
```

Rules can now name these subcommands with `|`, for example `+client|kill` or `-memory|arena`. v2.0 rejected such rules as unrecognized parameters.
Subcommands without their own ACL entry cannot be named this way: `+client|getname` returns `ERR Unrecognized parameter`.
[`ACL CAT`](../command-reference/acl/cat.md) lists the new entries as `CLIENT|KILL`, `MEMORY|ARENA` and so on, and lists `ACL` subcommands as `ACL|SAVE` instead of `ACL SAVE`. Update scripts that parse its output.

The categories of 65 commands changed. The most visible changes:

- `JSON.*`, `BF.*` and `CL.THROTTLE` gained `@read` or `@write`, and `@fast` or `@slow`.
- `FT.*` commands gained `@slow`. `FT.CREATE`, `FT.ALTER`, `FT.DROPINDEX` and `FT.SYNUPDATE` also gained `@write`, and `FT.CONFIG` gained `@admin` and `@dangerous`.
- `XGROUP` gained `@stream` and `@write`, `XINFO` gained `@read` and `@stream`, and `SHRINK` changed from `@read, @slow` to `@fast, @write`.
- `HGETALL` moved from `@fast` to `@slow`. `ZLEXCOUNT`, `BZPOPMIN`, `BZPOPMAX` and `XSETID` moved from `@slow` to `@fast`.
- `REPLTAKEOVER`, `DFLY` and `DFLYCLUSTER` are now `@admin, @dangerous, @slow`.

As a result, a user defined as `+@all -@write` can no longer run `JSON.SET`, `BF.ADD`, `CL.THROTTLE`, `FT.CREATE`, `XGROUP CREATE` or `SHRINK`, and a user defined as `-@all +@read` can now run `JSON.GET`, `BF.EXISTS` and `XINFO`.
`-@admin` now also denies `FT.CONFIG` and `REPLTAKEOVER`, and `-@dangerous` now also denies `FT.CONFIG`, `DFLY` and `DFLYCLUSTER`.

### ACL key permissions

[Key patterns](./acl.md#key-permissions) are checked more strictly:

- A command that both reads and writes a key, such as `INCR`, `GETDEL`, `LPOP` or `SET` with the `GET` option, needs read and write access to that key from one pattern: `~pattern` or `%RW~pattern`.
  A `%W~` pattern alone no longer allows it, and neither do two different patterns such as `%R~a* %W~a:*`.
  The same pattern given as both `%R~` and `%W~` is merged into one `~` pattern.
- `MEMORY USAGE`, `XINFO` and `JSON.DEBUG` now require read access to the key they inspect.
- [`RM`](../command-reference/generic/rm.md) now requires write access to all keys: `~*`, `%W~*` or `%RW~*`.

### ACL file and passwords

- If the file given with [`--aclfile`](./flags.md#--aclfile) is missing or cannot be parsed, Dragonfly logs `Could not load the acl file <path>: <reason>` and exits with code 1.
  v2.0 logged a warning and started with only the `default` user, which had no password unless `--requirepass` was set.
  Fix the file, or create an empty one, before you upgrade.
- A `#<hash>` password must be exactly 64 hexadecimal characters, the SHA-256 digest of the password. `ACL SETUSER` now accepts it too.
  A shorter or invalid hash returns `ERR Error in ACL SETUSER modifier: The password hash must be exactly 64 hexadecimal characters`, and the same hash in the ACL file stops startup.
  v2.0 accepted malformed hashes in ACL files without an error. Files written by `ACL SAVE` on v2.0 load unchanged.
- `CONFIG SET requirepass <password>` now replaces all passwords of the `default` user. v2.0 added the new password and kept the old ones.
  `CONFIG SET requirepass ""` makes `default` a `nopass` user and removes its passwords.
- `--jwt_validate` can only be set at startup. `CONFIG SET jwt_validate` returns `ERR Unknown option or number of arguments for CONFIG SET - 'jwt_validate'`.

### Network listeners

Without [`--bind`](./flags.md#--bind), v2.1 listens on `::` instead of `0.0.0.0` on hosts that support dual-stack sockets (on Linux, when `net.ipv6.bindv6only` is `0`), so one listener accepts both IPv4 and IPv6 clients.
IPv4 clients still appear with their IPv4 addresses, for example in `CLIENT LIST`.
The startup log shows the new address:

```text
AcceptServer - listening on :::6379
```

If Dragonfly must not accept IPv6 connections, set `--bind` explicitly, for example `--bind=0.0.0.0`.
The admin port does not follow `--bind`: even with `--bind` set, the admin listener uses `::` when `--admin_port` is set and [`--admin_bind`](./flags.md#--admin_bind) is empty. Set `--admin_bind` as well.

### TIME reply

[`TIME`](../command-reference/server-management/time.md) now returns its two elements as bulk strings, as Valkey does. v2.0 returned two integers.
Clients that check the reply type, and Lua scripts that call `redis.call('TIME')`, now get strings. In Lua, convert them with `tonumber()` where a number is needed.

### Snapshots and persistence

v2.1 writes hashes that have field expirations, such as those set with [`HSETEX`](../command-reference/hashes/hsetex.md), in the RDB encoding shared with Valkey (object type 22) instead of the Dragonfly-specific type 31.
This applies to Dragonfly-format snapshots, to `SAVE RDB` files and to `DUMP` payloads.
v2.1 still loads snapshots and `DUMP` payloads from older versions.

Versions older than v2.1 cannot read the new encoding. v2.0 fails to start from a snapshot that contains such a hash and logs:

```text
Unrecognized rdb object type: 22
Rdb load failed: Internal error when loading RDB file 8
```

`RESTORE` on v2.0 rejects such `DUMP` payloads with `ERR Bad data format`.
To roll back after v2.1 has written hashes with field expirations, replicate from the v2.1 instance to an instance that runs the older version, then promote it. Full sync to an older replica still uses the old encoding, and so does `DUMP` while such a replica is connected.

v2.1 also adds append-only file persistence, disabled by default (`--aof`). See [Append Only File (AOF)](./aof.md).

### Search

[`FT.INFO`](../command-reference/search/ft.info.md) output changed. Update clients that parse it by position or compare its values as text:

- `default_language` appears only when the index language is not `english`.
- `attributes` are listed in declaration order.
- Each attribute lists its parameters before its flags, and numbers use the shortest form: `WEIGHT 1 SORTABLE` instead of `SORTABLE WEIGHT 1.000000`.
- Sortable `NUMERIC` fields also show `UNF`.
- The index name and the attribute entries are bulk strings instead of simple strings.

[`FT.CREATE`](../command-reference/search/ft.create.md) now rejects a field declared with both `NOINDEX` and `INDEXMISSING`, which v2.0 accepted:

```shell
dragonfly> FT.CREATE idx ON HASH SCHEMA title TEXT NOINDEX INDEXMISSING
(error) ERR Field cannot be defined with both `NOINDEX` and `INDEXMISSING` `title`
```
