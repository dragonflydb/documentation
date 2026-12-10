---
description:  Learn how to use Redis CLIENT KILL command to terminate client connections by filters.
---

import PageTitle from '@site/src/components/PageTitle';

# CLIENT KILL

<PageTitle title="Redis CLIENT KILL Command (Documentation) | Dragonfly" />

## Syntax

    CLIENT KILL ip:port
    CLIENT KILL [ID client-id] [TYPE normal | master | replica | pubsub] [USER username]
      [ADDR ip:port] [LADDR ip:port] [SKIPME yes | no] [MAXAGE seconds]

**Time complexity:** O(N) where N is the number of client connections.

**ACL categories:** @slow, @connection, @admin, @dangerous

Terminate client connections that match the specified filters.

Dragonfly supports the following filters:

- `ID client-id`: kill a specific client by numeric ID, as returned by [`CLIENT ID`](./client-id.md) and [`CLIENT LIST`](./client-list.md).
- `TYPE type`: kill connections of the given type. `normal` matches regular client connections, `pubsub` matches connections that are subscribed to channels, and `replica` matches the connections of replicas to this instance; `slave` is accepted as an alias of `replica`. See `master` below.
- `USER username`: kill connections that are authenticated as the given [ACL](../../managing-dragonfly/acl.md) user.
- `ADDR ip:port`: kill connections made from the specified remote address.
- `LADDR ip:port`: kill connections made to the specified local bind address.
- `MAXAGE seconds`: kill connections that are older than the given number of seconds.
- `SKIPME yes | no`: with `yes`, which is the default, the calling connection is never killed. With `no`, it is killed as well if it matches the other filters.

Filters can be combined, and a connection is killed only if it matches all of them.

A single `ip:port` argument kills the connection made from this remote address. This form does not skip the calling connection.

Connections to the [admin port](../../managing-dragonfly/flags.md#--admin_port) can be killed only from the admin port. From the main port, filters that do not name a connection, such as `TYPE normal` and `USER`, skip them. If the request names an admin connection with `ID`, `ADDR`, `LADDR` or the `ip:port` form, or if `TYPE replica` matches a replica that is connected through the admin port, the command returns an error indicating how many were not terminated.

On a replica, the connection to its master cannot be killed: `CLIENT KILL TYPE master` returns an error. Use [`REPLICAOF NO ONE`](./replicaof.md) to stop replication.

## Return

- With a single `ip:port` argument: [Simple string reply](https://valkey.io/topics/protocol/#simple-strings): `OK` if the connection was terminated. If no connection has this address, the command returns the error `ERR No such client`.
- With filters: [Integer reply](https://valkey.io/topics/protocol/#integers): the number of client connections that were terminated.

## Examples

```shell
dragonfly> CLIENT KILL 127.0.0.1:6380
OK

dragonfly> CLIENT KILL ADDR 10.0.0.5:6379
(integer) 1

dragonfly> CLIENT KILL LADDR 127.0.0.1:6379
(integer) 1

dragonfly> CLIENT KILL ID 42
(integer) 1

dragonfly> CLIENT KILL TYPE pubsub
(integer) 2

dragonfly> CLIENT KILL USER alice TYPE normal
(integer) 1

dragonfly> CLIENT KILL MAXAGE 3600
(integer) 0
```

## Notes

- The command affects only connections that exist at the time of execution.
- For bulk termination, prefer using filters such as `TYPE`, `USER` or `LADDR`.
- A filter that Dragonfly does not support returns `ERR syntax error`.
