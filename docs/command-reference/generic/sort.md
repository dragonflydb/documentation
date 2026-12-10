---
description: "Discover how to use Redis SORT command for sorting elements in list, set or sorted sets."
---

import PageTitle from '@site/src/components/PageTitle';

# SORT

<PageTitle title="Redis SORT Command (Documentation) | Dragonfly" />

## Syntax

    SORT key [BY pattern] [LIMIT offset count] [GET pattern [GET pattern ...]] [ASC | DESC] [ALPHA] [STORE destination]

**Time complexity:** O(N+M\*log(M)) where N is the number of elements in the list or set to sort, and M the number of returned elements. When the elements are not sorted, complexity is O(N).

**ACL categories:** @write, @set, @sortedset, @list, @slow, @dangerous

Returns or stores the elements contained in the [list][tdtl], [set][tdts] or
[sorted set][tdtss] at `key`.

By default, sorting is numeric and elements are compared by their value
interpreted as double precision floating point number.
This is `SORT` in its simplest form:

[tdtl]: https://valkey.io/topics/data-types/#lists
[tdts]: https://valkey.io/topics/data-types/#sets
[tdtss]: https://valkey.io/topics/data-types/#sorted-sets

```
SORT mylist
```

Assuming `mylist` is a list of numbers, this command will return the same list
with the elements sorted from small to large.
In order to sort the numbers from large to small, use the `DESC` modifier:

```
SORT mylist DESC
```

When `mylist` contains string values and you want to sort them
lexicographically, use the `ALPHA` modifier:

```
SORT mylist ALPHA
```

Dragonfly is UTF-8 aware.

The `BY` modifier sorts elements using values read from keys formed by replacing
`*` in the pattern with each element. A pattern such as `key_*->field` reads a
field from a hash. Using `BY nosort` skips sorting.

The `GET` modifier returns values read from keys formed by its pattern instead
of the elements being sorted. It can be specified multiple times. `GET #`
returns the element itself, and a pattern such as `key_*->field` reads a field
from a hash. If a key or hash field does not exist, the corresponding result is
null.

For ACL users restricted by key patterns, a `BY` pattern containing `*` and any
`GET` option require read access to all keys, using `~*` or `%R~*`. Otherwise,
the command fails with a `NOPERM` error. `BY nosort` and other `BY` arguments
without `*` do not have this requirement.

With `--cluster_mode=yes`, a `BY` or `GET` pattern is rejected when it may form
keys in a different slot from the key being sorted. A pattern beginning with the
sorted key's hash tag, such as `SORT {user}:list BY {user}:weight_*`, is accepted.

The number of returned elements can be limited using the `LIMIT` modifier.
This modifier takes the `offset` argument, specifying the number of elements to
skip and the `count` argument, specifying the number of elements to return from
starting at `offset`.
The following example will return 10 elements of the sorted version of `mylist`,
starting at element 0 (`offset` is zero-based):

```
SORT mylist LIMIT 0 10
```

Almost all modifiers can be used together.
The following example will return the first 5 elements, lexicographically sorted
in descending order:

```
SORT mylist LIMIT 0 5 ALPHA DESC
```

The `STORE` modifier stores the sorted elements at `destination`. If the source
key does not exist, the destination is deleted and the command returns `0`.

## Return

Without `STORE`, [Array reply](https://valkey.io/topics/protocol/#arrays): list of sorted elements. When `GET` is used, the reply contains the values selected by the `GET` patterns.

With `STORE`, [Integer reply](https://valkey.io/topics/protocol/#integers): the number of elements stored at `destination`. If the source key does not exist, the reply is `0`.
