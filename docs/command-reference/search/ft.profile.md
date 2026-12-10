---
description: Uses SEARCH command to collect performance info
---

# FT.PROFILE

## Syntax

    FT.PROFILE index SEARCH | AGGREGATE [LIMITED] QUERY query

**Time complexity:** O(N)
**ACL categories:** @ft_search, @read

## Description

Apply the [`FT.SEARCH`](./ft.search.md) or [`FT.AGGREGATE`](./ft.aggregate.md) command to collect performance details.

## Required arguments

<details open>
<summary><code>index</code></summary>

is index name, created using the [`FT.CREATE`](./ft.create.md) command.
</details>

<details open>
<summary><code>SEARCH | AGGREGATE</code></summary>

specifies which command to profile.
- `SEARCH` profiles a search query
- `AGGREGATE` profiles an aggregation query

</details>

<details open>
<summary><code>LIMITED</code></summary>

enables limited profiling mode (planned feature).

:::info Future functionality
The `LIMITED` option is planned for future releases but full functionality is not currently implemented in Dragonfly.
:::
</details>

<details open>
<summary><code>QUERY query</code></summary>

is query string, sent to the [`FT.SEARCH`](./ft.search.md) or [`FT.AGGREGATE`](./ft.aggregate.md) command to collect performance details.
The query uses the [query syntax](./query-syntax.md) of `FT.SEARCH`.
</details>

## Return

`FT.PROFILE` returns an array reply with two elements.
The first element holds the results of the query, in the format of [`FT.SEARCH`](./ft.search.md#return).
The second element is the profile, an array whose first element has the following fields:

- `took`: time in microseconds (μs) used to execute the query.
- `hits`: number of documents returned by the query.
- `serialized`: number of documents serialized by the query.

The rest of the profile elements represent an execution tree on every Dragonfly shard with timings.
Each node of a tree has `total_time`, `operation`, `self_time` and `processed`, and a node with nested operations lists them under `children`.

With RESP3, `FT.PROFILE` returns a map with two entries: `Results` holds the results of the query, in the RESP3 format of [`FT.SEARCH`](./ft.search.md#return), and `Profile` holds the profile, with its elements as maps.

## Examples

<details open>
<summary><b>Collect performance information about an index</b></summary>

The server in this example runs with `--proactor_threads=2`, so the profile has two execution trees.

```bash
dragonfly> HSET blog:post:1 title "blog post 1" published_at 1701210030 category "default" description "this is a blog"
(integer) 4

dragonfly> FT.CREATE idx ON HASH PREFIX 1 blog:post: SCHEMA title TEXT SORTABLE published_at NUMERIC SORTABLE category TAG SORTABLE description TEXT NOINDEX
OK

dragonfly> FT.PROFILE idx SEARCH QUERY "@category:{default}"
1) 1) (integer) 1
   2) "blog:post:1"
   3) 1) "description"
      2) "this is a blog"
      3) "published_at"
      4) "1701210030"
      5) "title"
      6) "blog post 1"
      7) "category"
      8) "default"
2) 1) 1) "took"
      2) (integer) 64
      3) "hits"
      4) (integer) 1
      5) "serialized"
      6) (integer) 1
   2) 1) "took"
      2) (integer) 3
      3) "tree"
      4)  1) total_time
          2) (integer) 2
          3) operation
          4) Field{category}
          5) self_time
          6) (integer) 2
          7) processed
          8) (integer) 0
          9) children
         10) 1) 1) total_time
                2) (integer) 0
                3) operation
                4) Tags{default}
                5) self_time
                6) (integer) 0
                7) processed
                8) (integer) 0
   3) 1) "took"
      2) (integer) 11
      3) "tree"
      4)  1) total_time
          2) (integer) 4
          3) operation
          4) Field{category}
          5) self_time
          6) (integer) 1
          7) processed
          8) (integer) 1
          9) children
         10) 1) 1) total_time
                2) (integer) 3
                3) operation
                4) Tags{default}
                5) self_time
                6) (integer) 3
                7) processed
                8) (integer) 1
```
</details>

## See also

[`FT.SEARCH`](./ft.search.md) | [`FT.AGGREGATE`](./ft.aggregate.md)

## Related topics

- [Valkey Search](https://valkey.io/topics/search/)
