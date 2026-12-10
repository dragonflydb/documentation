---
description:  Learn how to use Redis COMMAND INFO to get details for a specific command.
---

import PageTitle from '@site/src/components/PageTitle';

# COMMAND INFO

<PageTitle title="Redis COMMAND INFO Command (Documentation) | Dragonfly" />

## Syntax

    COMMAND INFO command-name [command-name ...]

**Time complexity:** O(1)

**ACL categories:** @slow, @connection

Returns information about the specified Dragonfly commands.

This is a focused variant of `COMMAND` that returns details only for the given command names.

Each element of the reply matches one entry of the `COMMAND` output:

1. Name
2. Arity
3. Flags
4. First key
5. Last key
6. Step
7. ACL categories

## Return

[Array reply](https://valkey.io/topics/protocol/#arrays): a nested array with one element for each given command name, in the same order. If a command does not exist, its element is a [null reply](https://valkey.io/topics/protocol/#nulls).

## Examples

```shell
dragonfly> COMMAND INFO GET
1) 1) GET
   2) (integer) 2
   3) 1) readonly
      2) fast
   4) (integer) 1
   5) (integer) 1
   6) (integer) 1
   7) 1) @READ
      2) @STRING
      3) @FAST
```

```shell
dragonfly> COMMAND INFO UNKNOWN_COMMAND
1) (nil)
```

## Tips

- Command names are case-insensitive.
- The output schema is stable but may include more fields in future versions.
- See [`COMMAND`](./command.md) for the general reply format.


## See also

[`COMMAND`](./command.md) | [`COMMAND COUNT`](./command-count.md) | [`ACL CAT`](../acl/cat.md)
