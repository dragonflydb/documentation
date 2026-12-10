---
description: "Known limits on key counts, collection sizes, TTLs, and argument sizes in Dragonfly."
sidebar_position: 10
---

# Known Limitations

Listed below are known Dragonfly limitations:

* Each Dragonfly instance can handle up to two billion keys *per CPU thread*.
* Lists, Sets and Hashes can contain up to two billion values.
* Key TTLs are limited to `2^28 - 1` seconds, which is about 8.5 years. If a TTL is higher than that,
  Dragonfly quietly rounds it down to this limit.
* Each command can contain up to `2^16` arguments (can be changed with the `max_multi_bulk_len` flag).
* Each argument can be up to 2GB long (can be changed with the `max_bulk_len` flag).
* `SETRANGE`, `SETBIT` and `BITFIELD` can extend a string value up to 256MB.
