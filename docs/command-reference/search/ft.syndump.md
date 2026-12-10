---
description: Dumps the synonyms from an index
---

# FT.SYNDUMP

## Syntax

    FT.SYNDUMP index

**Time complexity:** O(1)
**ACL categories:** @ft_search

## Description

Dumps all synonym groups that exist in the given index.

## Required arguments

<details open>
<summary><code>index</code></summary>

is index name. You must first create the index using the [`FT.CREATE`](./ft.create.md) command.
</details>

## Return

`FT.SYNDUMP` returns a flat array in which each term is followed by an array of the synonym groups that contain it.
With RESP3, it returns a map of terms to their groups.

## Examples

<details open>
<summary><b>Dump synonym groups</b></summary>

```bash
dragonfly> FT.CREATE idx ON HASH PREFIX 1 doc: SCHEMA title TEXT
OK
dragonfly> FT.SYNUPDATE idx synonym hello hi shalom
OK
dragonfly> FT.SYNDUMP idx
1) "shalom"
2) 1) "synonym"
3) "hello"
4) 1) "synonym"
5) "hi"
6) 1) "synonym"
```
</details>

## See also

[`FT.SYNUPDATE`](./ft.synupdate.md)

## Related topics

- [Valkey Search](https://valkey.io/topics/search/)
