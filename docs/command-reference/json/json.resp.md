---
description: Learn how to use the Redis JSON.RESP command to change the response format of JSON commands.
---
import PageTitle from '@site/src/components/PageTitle';

# JSON.RESP

<PageTitle title="Redis JSON.RESP Command (Documentation) | Dragonfly" />

## Syntax

    JSON.RESP key [path]

**Time complexity:** O(N) when path is evaluated to a single value, where N is the size of the value, O(N) when path is evaluated to multiple values, where N is the size of the key

**ACL categories:** @json, @fast, @read

Return the JSON in `key` in [Redis serialization protocol specification](https://valkey.io/topics/protocol/) form

[Examples](#examples)

## Required arguments

<details open>
<summary><code>key</code></summary>

is key to parse.

</details>

## Optional arguments

<details open>
<summary><code>path</code></summary>

is JSONPath to specify. Default is root `$`. This command uses the following mapping from JSON to RESP:

*   JSON `null` maps to the bulk string reply.
*   JSON `false` and `true` values map to the simple string reply.
*   JSON number maps to the integer reply or bulk string reply, depending on type.
*   JSON string maps to the bulk string reply.
*   JSON array is represented as an array reply in which the first element is the simple string reply `[`, followed by the array's elements.
*   JSON object is represented as an array reply in which the first element is the simple string reply `{`. Each successive entry represents a key-value pair as a two-entry array reply of the bulk string reply.

For more information about replies, see [Redis serialization protocol specification](https://valkey.io/topics/protocol/).

</details>

## Return

JSON.RESP returns an array reply specified as the JSON's RESP form detailed in [Redis serialization protocol specification](https://valkey.io/topics/protocol/).

## Examples

<details open>
<summary><b>Return an array of RESP details about a document</b></summary>

Create a JSON document.

``` bash
dragonfly> JSON.SET item:2 $ '{"name":"Wireless earbuds","description":"Wireless Bluetooth in-ear headphones","connection":{"wireless":true,"type":"Bluetooth"},"price":64.99,"stock":17,"colors":["black","white"], "max_level":[80, 100, 120]}'
OK
```

Get all RESP details about the document.

``` bash
dragonfly> JSON.RESP item:2
1) {
2) 1) "colors"
   2) 1) [
      2) "black"
      3) "white"
3) 1) "connection"
   2) 1) {
      2) 1) "type"
         2) "Bluetooth"
      3) 1) "wireless"
         2) true
4) 1) "description"
   2) "Wireless Bluetooth in-ear headphones"
5) 1) "max_level"
   2) 1) [
      2) (integer) 80
      3) (integer) 100
      4) (integer) 120
6) 1) "name"
   2) "Wireless earbuds"
7) 1) "price"
   2) "64.99"
8) 1) "stock"
   2) (integer) 17
```

</details>

## See also

`JSON.SET` | `JSON.ARRLEN`

## Related topics

* [Valkey JSON](https://valkey.io/topics/valkey-json/)
* [Index JSON documents with Valkey Search](https://valkey.io/topics/search-data-formats/)
