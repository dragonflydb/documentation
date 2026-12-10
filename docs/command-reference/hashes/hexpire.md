---
description: "HEXPIRE command to set the expiration time of specific values."
---

import PageTitle from '@site/src/components/PageTitle';

# HEXPIRE

<PageTitle title="Redis HEXPIRE Command (Documentation) | Dragonfly" />

## Syntax

    HEXPIRE key seconds [NX | XX | GT | LT] FIELDS numfields field [field field ...]

**Time complexity:** O(N) where N is the number of arguments to the command

**ACL categories:** @write, @hash, @fast

Set an expiration (TTL or time to live) on one or more fields of a given hash key.
You must specify at least one field.
Field(s) will automatically be deleted from the hash key when their TTLs expire.

## Options

- `NX`: Expiry will only be set if the field has no expiry.
- `XX`: Expiry will only be set if the field has an existing expiry.
- `GT`: Expiry will only be set if the new expiry is greater than current one.
- `LT`: Expiry will only be set if the new expiry is less than current one.

## Return

[Array reply](https://valkey.io/topics/protocol/#arrays):

- Integer reply: `-2` if no such field exists in the provided hash key, or the provided key does not exist.
- Integer reply: `0` if the specified `NX`, `XX`, `GT`, or `LT` condition was not met.
- Integer reply: `1` if the expiration time was set/updated.
- Integer reply: `2` when `HEXPIRE` is called with 0 seconds.

[Simple error reply](https://valkey.io/topics/protocol/#simple-errors):

- If parsing failed, mandatory arguments are missing, unknown arguments are specified, or argument values are of the wrong type or out of range, an error is returned.
- If the provided key exists but is not a hash, an error is returned.

## Examples

```shell
dragonfly> HEXPIRE no-key 20 FIELDS 2 field1 field2
1) (integer) -2
2) (integer) -2
dragonfly> HSET mykey field1 "hello" field2 "world"
(integer) 2
dragonfly> HEXPIRE mykey 10 FIELDS 3 field1 field2 field3
1) (integer) 1
2) (integer) 1
3) (integer) -2
# wait for more than 10 seconds
dragonfly> HGETALL mykey
(empty array)
```
