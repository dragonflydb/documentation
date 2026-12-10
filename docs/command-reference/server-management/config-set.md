---
description:  Learn how to use Redis CONFIG SET command to set the configuration of the server.
---

import PageTitle from '@site/src/components/PageTitle';

# CONFIG SET

<PageTitle title="Redis CONFIG SET Command (Documentation) | Dragonfly" />

## Syntax

    CONFIG SET parameter value

**Time complexity:** O(1)

**ACL categories:** @admin, @slow, @dangerous

The `CONFIG SET` command is used in order to reconfigure the server at runtime without the need to restart Dragonfly.

The list of configuration parameters supported by `CONFIG SET` can be obtained by issuing the `CONFIG GET *` command,
which is the symmetrical command used to obtain information about the configuration of a running Dragonfly instance.
`dbnum` and `dir` are listed too, but can only be set at startup.
See the [`CONFIG GET` documentation](./config-get.md) for more details.

Note we only support configuring a single parameter at a time.

## Return

[Simple string reply](https://valkey.io/topics/protocol/#simple-strings): `OK` when the configuration was set properly, error otherwise.

## Examples

```shell
dragonfly> CONFIG SET maxmemory 10gb
OK

dragonfly> CONFIG GET *
  1) "table_growth_margin"
  2) "0.15"
  3) "MAXSEARCHRESULTS"
  4) "1000000"
  5) "tls_cert_file"
  6) ""
  7) "tls_ca_cert_file"
  8) ""
  9) "snapshot_cron"
 10) ""
 11) "serialization_max_chunk_size"
 12) "65536"
 13) "max_busy_squash_usec"
 14) "1000"
 15) "dbfilename"
 16) "dump-{timestamp}"
 17) "tracking_table_max_keys"
 18) "-1"
 19) "lua_undeclared_keys_shas"
 20) ""
 21) "pipeline_wait_batch_usec"
 22) "0"
 23) "masteruser"
 24) ""
 25) "pipeline_squash"
 26) "1"
 27) "managed_service_info"
 28) "false"
 29) "cluster_announce_ip"
 30) ""
 31) "requirepass"
 32) ""
 33) "rss_oom_deny_ratio"
 34) "1.25"
 35) "log_squash_info_threshold_usec"
 36) "2147483648"
 37) "always_flush_pipeline"
 38) "false"
 39) "maxclients"
 40) "64000"
 41) "tiered_min_ttl_to_offload_ms"
 42) "5000"
 43) "masterauth"
 44) ""
 45) "cf_max_expansions"
 46) "32"
 47) "cf_initial_size"
 48) "1024"
 49) "tiered_min_value_size"
 50) "64"
 51) "tls"
 52) "false"
 53) "max_segment_to_consider"
 54) "4"
 55) "acllog_max_len"
 56) "32"
 57) "dir"
 58) ""
 59) "enable_heartbeat_eviction"
 60) "true"
 61) "timeout"
 62) "0"
 63) "snapshot_output_buffer_limit"
 64) "67108864"
 65) "tcp_keepalive"
 66) "300"
 67) "tiered_upload_threshold"
 68) "0.1"
 69) "replica_partial_sync"
 70) "true"
 71) "tiered_repack_scan_budget_us"
 72) "0"
 73) "scheduler_background_warrant"
 74) "5"
 75) "pipeline_squash_limit"
 76) "1073741824"
 77) "shard_thread_busy_polling_usec"
 78) "0"
 79) "background_snapshotting"
 80) "false"
 81) "pipeline_buffer_limit"
 82) "134217728"
 83) "tiered_max_pending_bytes"
 84) "262144"
 85) "max_busy_read_usec"
 86) "200"
 87) "background_debug_jobs"
 88) "false"
 89) "send_timeout"
 90) "0"
 91) "tls_ca_cert_dir"
 92) ""
 93) "scheduler_background_budget"
 94) "50000"
 95) "notify_keyspace_events"
 96) ""
 97) "replica_priority"
 98) "100"
 99) "slowlog_log_slower_than"
100) "10000"
101) "search.query-string-bytes"
102) "10240"
103) "tls_key_file"
104) ""
105) "lua_float_as_int_shas"
106) ""
107) "tiered_offload_threshold"
108) "0.5"
109) "cf_expansion_factor"
110) "1"
111) "max_squashed_cmd_num"
112) "100"
113) "dbnum"
114) "16"
115) "max_eviction_per_heartbeat"
116) "100"
117) "tiered_repack_max_reads"
118) "10"
119) "tiered_offload_scan_budget_us"
120) "100"
121) "aclfile"
122) ""
123) "slowlog_max_len"
124) "20"
125) "slot_migration_throttle_us"
126) "0"
127) "tiered_experimental_hash_support"
128) "false"
129) "replication_timeout"
130) "30000"
131) "cf_max_iterations"
132) "20"
133) "tiered_experimental_list_support"
134) "false"
135) "lua_mem_gc_threshold"
136) "10000000"
137) "announce_port"
138) "0"
139) "migration_finalization_timeout_ms"
140) "30000"
141) "tiered_defrag_scan_budget_us"
142) "2"
143) "tiered_max_pending_defrags"
144) "50"
145) "maxmemory"
146) "10737418240"
147) "tiered_repack_acceptable_waste"
148) "2"
149) "enable_heartbeat_rss_eviction"
150) "true"
151) "write_connection_throttling_sleep_usec"
152) "0"
153) "cf_bucket_size"
154) "2"
155) "tiered_experimental_cooling"
156) "true"
157) "scheduler_background_sleep_prob"
158) "50"
159) "snapshot_egress_limit_bytes"
160) "0"
```
