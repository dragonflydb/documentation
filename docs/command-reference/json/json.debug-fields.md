---
description: Learn how to use Redis `JSON.DEBUG FIELDS` to get the field names in a JSON object for efficient debugging.
---

import PageTitle from '@site/src/components/PageTitle';

# JSON.DEBUG FIELDS

<PageTitle title="Redis `JSON.DEBUG FIELDS` Command (Documentation) | Dragonfly" />

## Syntax

    JSON.DEBUG fields key [path]

**Time complexity:** N/A

**ACL categories:** @json, @fast, @read

Report the number of fields in the JSON element.
If `path` is not provided, the whole document is used.

## Return

[Array reply](https://valkey.io/topics/protocol/#arrays): a list that represents the number of fields of JSON value at each path.

[Integer reply](https://valkey.io/topics/protocol/#integers): the number of fields of the whole document when `path` is not provided.

## Examples

Check the number of fields in a JSON object.
Note that the command reports the total number of fields at a path, including those from child objects.

```shell
dragonfly> JSON.SET obj_doc $ '{"a":1, "b":2, "c":{"k1":1,"k2":2}}'
OK

dragonfly> JSON.DEBUG fields obj_doc '$.a'
1) (integer) 1

dragonfly> JSON.DEBUG fields obj_doc '$.b'
1) (integer) 1

dragonfly> JSON.DEBUG fields obj_doc '$.c'
1) (integer) 2

dragonfly> JSON.DEBUG fields obj_doc '$'
1) (integer) 5
```

Check the number of fields in a JSON array.
Note that the array itself has 9 elements.
Among these 9 elements, there is one object `{"a":1,"b":2}` with 2 fields, and one array `[1,2,3,4]` with 4 fields.
So in total, there are 9 + 2 + 4 = 15 fields.

```shell
dragonfly> JSON.SET arr_doc . '[1, 2.3, "foo", true, null, {}, [], {"a":1,"b":2}, [1,2,3,4]]'
OK

dragonfly> JSON.GET arr_doc '$[*]'
"[1,2.3,\"foo\",true,null,{},[],{\"a\":1,\"b\":2},[1,2,3,4]]"

dragonfly> JSON.DEBUG fields arr_doc '$[*]'
1) (integer) 1  # 1
2) (integer) 1  # 2.3
3) (integer) 1  # "foo"
4) (integer) 1  # true
5) (integer) 1  # null
6) (integer) 0  # {}
7) (integer) 0  # []
8) (integer) 2  # {"a":1,"b":2}
9) (integer) 4  # [1,2,3,4]

dragonfly> JSON.DEBUG fields arr_doc '$[7:9]'
1) (integer) 2  # {"a":1,"b":2}
2) (integer) 4  # [1,2,3,4]

dragonfly> JSON.DEBUG fields arr_doc '$'
1) (integer) 15
```

## See also

[`JSON.DEBUG MEMORY`](./json.debug-memory.md) | [`JSON.DEBUG HELP`](./json.debug-help.md)

## Related Topics

- [Valkey JSON](https://valkey.io/topics/valkey-json/)
- [Index JSON documents with Valkey Search](https://valkey.io/topics/search-data-formats/)
