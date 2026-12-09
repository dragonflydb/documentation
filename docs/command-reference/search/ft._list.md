---
description: Returns a list of all existing indexes
---

# FT._LIST

## Syntax

    FT._LIST

**Time complexity:** O(1)

**ACL categories:** @ft_search, @slow, @admin

## Description

Return a list of all existing indexes.

The prefix `_` in the command indicates that this is a temporary command.
In the future, a `SCAN` type of command will be added for use when a database contains a large number of indices.

## Return

[Array reply](https://valkey.io/topics/protocol/#arrays) with index names. With RESP3, the names are returned as a set reply.

## Examples

```bash
dragonfly> FT._LIST
1) "idx"
2) "movies"
3) "imdb"
```

## Related topics

- [Valkey Search](https://valkey.io/topics/search/)
