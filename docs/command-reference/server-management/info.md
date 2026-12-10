---
description:  Learn how to use Redis INFO command to yield information and statistics of the server.
---

import PageTitle from '@site/src/components/PageTitle';

# INFO

<PageTitle title="Redis INFO Command (Documentation) | Dragonfly" />

## Syntax

    INFO [section [section ...]]

**Time complexity:** Depends on the requested sections and the metrics they collect.

**ACL categories:** @slow, @dangerous

The `INFO` command returns information and statistics about the server in a
format that is simple to parse by computers and easy to read by humans.
When `INFO` is called through a TLS listener, the `server` section can also
include the subject, issuer, and validity period of the listener's certificate.

The optional parameters can be used to select one or more sections of information:

*   `server`: General information about the Dragonfly server
*   `clients`: Client connections section
*   `memory`: Memory consumption related information
*   `persistence`: Persistence related information
*   `stats`: General statistics
*   `replication`: Master/replica replication information
*   `cpu`: CPU consumption statistics
*   `commandstats`: Command statistics
*   `latencystats`: Command latency statistics
*   `keyspace`: Database related statistics
*   `errorstats`: Error statistics

It can also take the following values:

*   `all`: Return all sections (excluding module generated ones)

When no parameter is provided, the default output is returned. It includes the
`memory` and `latencystats` sections, but not the `commandstats` section.

## Return

[Bulk string reply](https://valkey.io/topics/protocol/#bulk-strings): as a collection of text lines.

Lines can contain a section name (starting with a # character) or a property.
All the properties are in the form of `field:value` terminated by `\r\n`.

``` bash
dragonfly> INFO
# Server
redis_version:7.4.0
dragonfly_version:df-v2.2.0
redis_mode:standalone
arch_bits:64
process_id:6
run_id:8046a582d33e41c674dfb7bdaf3ee532cfbc1cc0
os:Linux 7.2.12-orbstack-00394-gbecdd6130068 aarch64
thread_count:18
multiplexing_api:iouring
tcp_port:6379
uptime_in_seconds:2
uptime_in_days:0
hz:100
executable:dragonfly
config_file:

# Clients
connected_clients:1
max_clients:64000
client_read_buffer_bytes:256
blocked_clients:0
pipeline_queue_length:1
send_delay_ms:0
timeout_disconnects:0

# Memory
used_memory:5088544
used_memory_human:4.85MiB
used_memory_peak:5088544
used_memory_peak_human:4.85MiB
fibers_stack_vms:7249904
fibers_count:111
used_memory_rss:34234368
used_memory_rss_human:32.65MiB
used_memory_peak_rss:34037760
maxmemory:33999080652
maxmemory_human:31.66GiB
used_memory_lua:0
object_used_memory:16
type_used_memory_key:16
table_used_memory:4652928
prime_capacity:120960
num_entries:100001
inline_keys:100000
small_string_bytes:0
pipeline_cache_bytes:640
dispatch_queue_bytes:0
pipeline_queue_bytes:320
dispatch_queue_subscriber_bytes:0
dispatch_queue_peak_bytes:320
client_read_buffer_peak_bytes:256
tls_bytes:131144
snapshot_serialization_bytes:0
commands_squashing_replies_bytes:0
psync_buffer_size:0
psync_buffer_bytes:0
cache_mode:store
maxmemory_policy:noeviction
replication_streaming_buffer_bytes:0
replication_full_sync_buffer_bytes:0

# Stats
total_connections_received:3
total_handshakes_started:0
total_handshakes_completed:0
total_commands_processed:100008
instantaneous_ops_per_sec:16667
total_pipelined_commands:8
pipeline_throttle_total:0
batch_read_commands_total:0
batch_write_commands_total:0
batch_read_commands_bytes:0
batch_write_commands_bytes:0
rw_throttle_batches_total:0
pipelined_latency_usec:5153
total_net_input_bytes:276
connection_migrations:0
connection_recv_provided_calls:0
total_net_output_bytes:57001
rdb_save_usec:0
rdb_save_count:0
big_value_preemptions:0
compressed_blobs:0
instantaneous_input_kbps:-1
instantaneous_output_kbps:-1
rejected_connections:-1
expired_keys:0
evicted_keys:0
total_heartbeat_expired_keys:0
total_heartbeat_expired_bytes:0
total_heartbeat_expired_calls:181
hard_evictions:0
garbage_checked:0
garbage_collected:0
bump_ups:0
stash_unloaded:0
oom_rejections:0
traverse_ttl_sec:1445
delete_ttl_sec:0
keyspace_hits:1
keyspace_misses:1
keyspace_mutations:100001
total_reads_processed:9
total_writes_processed:5259
defrag_attempt_total:0
defrag_realloc_total:0
defrag_task_invocation_total:0
async_delete_task_invocation_total:0
borrowed_strings_sent_total:0
blocked_on_interpreter:0
lua_interpreter_cnt:0
lua_blocked_total:0
lua_interpreter_return:0
lua_force_gc_calls:0
lua_gc_freed_memory_total:0
lua_gc_duration_total_sec:0
total_journal_omits:0
total_serialize_skips:0
tracking_total_keys:0
tracking_keys_conn_mem:0
tracking_evicted_keys:0

# Replication
role:master
connected_slaves:0
master_replid:8046a582d33e41c674dfb7bdaf3ee532cfbc1cc0

# Modules
module:name=ReJSON,ver=20000,api=1,filters=0,usedby=[search],using=[],options=[handle-io-errors]
module:name=search,ver=20000,api=1,filters=0,usedby=[],using=[ReJSON],options=[handle-io-errors]

# Keyspace
db0:keys=100001,expires=1,hits=1,misses=1,hit_ratio=50.00,avg_ttl=-1

# Cpu
used_cpu_sys:0.36746
used_cpu_user:0.148132
used_cpu_sys_children:0.0
used_cpu_user_children:0.829
used_cpu_sys_main_thread:0.1883
used_cpu_user_main_thread:0.10358

# Cluster
cluster_enabled:0
migration_errors_total:0
total_migrated_keys:0

# Latencystats
```

## Notes

Please note depending on the version of Dragonfly some of the fields have been
added or removed. A robust client application should therefore parse the
result of this command by skipping unknown properties, and gracefully handle
missing fields.

Here is the meaning of all fields in the **server** section:

*   `dragonfly_version`: Version of the Dragonfly server
*   `redis_mode`: The server's mode ("standalone", "sentinel" or "cluster")
*   `arch_bits`: Architecture (32 or 64 bits)
*   `run_id`: Identifier of the Dragonfly server. While the instance is a master, it has the same value as `master_replid` in the replication section
*   `multiplexing_api`: Event loop mechanism used by Dragonfly
*   `tcp_port`: TCP/IP listen port
*   `uptime_in_seconds`: Number of seconds since Dragonfly server start
*   `uptime_in_days`: Same value expressed in days

Here is the meaning of all fields in the **clients** section:

*   `connected_clients`: Number of client connections (excluding connections
     from replicas)
*   `client_read_buffer_bytes`: Client read buffer size in bytes
*   `blocked_clients`: Number of clients pending on a blocking call (`BLPOP`,
     `BRPOP`, `BRPOPLPUSH`, `BLMOVE`, `BZPOPMIN`, `BZPOPMAX`)

Here is the meaning of all fields in the **memory** section:

*   `used_memory`: Total number of bytes allocated by Dragonfly using its
     allocator
*   `used_memory_human`: Human readable representation of previous value
*   `used_memory_peak`: Peak memory consumed by Dragonfly (in bytes)
*   `used_memory_rss`: Number of bytes that Dragonfly allocated as seen by the
     operating system (a.k.a resident set size). This is the number reported by
     tools such as `top(1)` and `ps(1)`
*   `used_memory_rss_human`: Human readable representation of previous value
*   `maxmemory`: The value of the `maxmemory` configuration directive
*   `maxmemory_human`: Human readable representation of previous value

Ideally, the `used_memory_rss` value should be only slightly higher than
`used_memory`. When rss >> used, a large difference may mean there is (external) memory fragmentation.

When Dragonfly frees memory, the memory is given back to the allocator, and the
allocator may or may not give the memory back to the system. There may be
a discrepancy between the `used_memory` value and memory consumption as
reported by the operating system. It may be due to the fact memory has been
used and released by Dragonfly, but not given back to the system. The
`used_memory_peak` value is generally useful to check this point.

Here is the meaning of all fields in the **persistence** section:

* `last_success_save`: Epoch based timestamp of last successful save
* `last_success_save_duration_sec`: Duration of the last save operation in seconds
* `last_saved_file`: File path of last save file
* `aof_enabled`: `1` if the [append-only file](../../managing-dragonfly/aof.md) is enabled, otherwise `0`. With AOF enabled, the section also has the `aof_*` fields described in [Monitoring](../../managing-dragonfly/aof.md#monitoring)

Here is the meaning of all fields in the **stats** section:

*   `total_connections_received`: Total number of connections accepted by the
     server
*   `total_commands_processed`: Total number of commands processed by the server
*   `instantaneous_ops_per_sec`: Number of commands processed per second
*   `total_pipelined_commands`: Total number of commands pipelined to the server
*   `total_net_input_bytes`: The total number of bytes read from the network
*   `total_net_output_bytes`: The total number of bytes written to the network
*   `instantaneous_input_kbps`: The network's read rate per second in KB/sec
*   `instantaneous_output_kbps`: The network's write rate per second in KB/sec
*   `rejected_connections`: Number of connections rejected because of
     `maxclients` limit
*   `expired_keys`: Total number of key expiration events
*   `evicted_keys`: Number of evicted keys due to `maxmemory` limit
*   `keyspace_hits`: Number of successful lookup of keys in the main dictionary
*   `keyspace_misses`: Number of failed lookup of keys in the main dictionary
*   `total_reads_processed`: Total number of read events processed
*   `total_writes_processed`: Total number of write events processed
*   `tracking_total_keys`: Number of keys in the [client tracking](./client-tracking.md) table
*   `tracking_keys_conn_mem`: Estimated memory in bytes used by the client tracking table: the tracked keys and the sets of connections that track them
*   `tracking_evicted_keys`: Number of tracked keys that were dropped from the table, with invalidation messages sent to their clients, because of the [`--tracking_table_max_keys`](../../managing-dragonfly/flags.md#--tracking_table_max_keys) limit

Here is the meaning of all fields in the **replication** section:

*   `role`: Value is "master" if the instance is replica of no one, or "slave" if the instance is a replica of some master instance
*   `master_replid`: The replication ID of the Dragonfly server
*   `connected_slaves`: Number of connected replicas

If the instance is a replica, these additional fields are provided:

*   `master_host`: Host or IP address of the master
*   `master_port`: Master listening TCP port
*   `master_link_status`: Status of the link (up/down)
*   `master_last_io_seconds_ago`: Number of seconds since the last interaction
     with master
*   `master_sync_in_progress`: Indicate the master is syncing to the replica

For each replica, the following line is added:

*   `slaveXXX`: id, IP address, port

Here is the meaning of all fields in the **cpu** section:

*   `used_cpu_sys`: System CPU consumed by the Dragonfly server, which is the sum of system CPU consumed by all threads of the server process (main thread and background threads)
*   `used_cpu_user`: User CPU consumed by the Dragonfly server, which is the sum of user CPU consumed by all threads of the server process (main thread and background threads)
*   `used_cpu_sys_children`: System CPU consumed by the background processes
*   `used_cpu_user_children`: User CPU consumed by the background processes
*   `used_cpu_sys_main_thread`: System CPU consumed by the Dragonfly server main thread
*   `used_cpu_user_main_thread`: User CPU consumed by the Dragonfly server main thread

The **commandstats** section provides statistics based on the command type,
 including the number of calls that reached command execution (not rejected),
 the total CPU time consumed by these commands, the average CPU consumed
 per command execution, the number of rejected calls
 (errors prior command execution), and the number of failed calls
 (errors within the command execution).

For each command type, the following line is added:

*   `cmdstat_XXX`: `XXX` - number of calls

The **keyspace** section provides statistics on the main dictionary of each
database.
The statistics are the number of keys, the number of keys with an expiration,
and the number of key lookup hits and misses with the hit ratio in percent.

For each database, the following line is added:

*   `dbXXX`: `keys=XXX,expires=XXX,hits=XXX,misses=XXX,hit_ratio=XXX,avg_ttl=XXX`

[hcgcpgp]: http://code.google.com/p/google-perftools/
