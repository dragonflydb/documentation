---
description: "Print ACL categories and the commands that belong to each category in Dragonfly."
---

import PageTitle from '@site/src/components/PageTitle';

# ACL CAT

<PageTitle title="Redis ACL CAT Command (Documentation) | Dragonfly" />

## Syntax

    ACL CAT [category]

**ACL categories:** @slow

The command shows the available ACL categories if called without arguments.
If a category name is given, the command shows all the Dragonfly commands in the specified category.

## Return

[Array reply](https://valkey.io/topics/protocol/#arrays)

## Examples

```shell
dragonfly> ACL CAT
 1) KEYSPACE
 2) READ
 3) WRITE
 4) SET
 5) SORTEDSET
 6) LIST
 7) HASH
 8) STRING
 9) BITMAP
10) HYPERLOG
11) GEO
12) STREAM
13) PUBSUB
14) ADMIN
15) FAST
16) SLOW
17) BLOCKING
18) DANGEROUS
19) CONNECTION
20) TRANSACTION
21) SCRIPTING
22) CUCKOO_FILTER
23) TOPK
24) CMS
25) BLOOM
26) FT_SEARCH
27) THROTTLE
28) JSON
```

With [category]:

```shell
dragonfly> ACL CAT STRING
 1) PREPEND
 2) SETRANGE
 3) DECRBY
 4) MSETNX
 5) MGET
 6) MSET
 7) GETRANGE
 8) PSETEX
 9) SUBSTR
10) INCRBYFLOAT
11) SET
12) GETDEL
13) INCR
14) SETNX
15) GET
16) APPEND
17) STRLEN
18) GETEX
19) GETSET
20) SETEX
21) DECR
22) INCRBY
23) GAT
24) DIGEST
25) DELEX
```
