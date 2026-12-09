---
description:  Learn how to use Redis CLIENT HELP command to list all CLIENT subcommands and their descriptions.
---

import PageTitle from '@site/src/components/PageTitle';

# CLIENT HELP

<PageTitle title="Redis CLIENT HELP Command (Documentation) | Dragonfly" />

## Syntax

    CLIENT HELP

**Time complexity:** O(1)

**ACL categories:** @slow, @connection

The `CLIENT HELP` command returns a helpful text describing the different `CLIENT` subcommands supported by Dragonfly.

## Return

[Array reply](https://valkey.io/topics/protocol/#arrays): a list of subcommands and their descriptions.

## Example

The output of the `CLIENT HELP` command includes entries similar to the following (as implemented in Dragonfly):

```shell
dragonfly> CLIENT HELP
 1) CLIENT <subcommand> [<arg> [value] [opt] ...]. Subcommands are:
 2) CACHING (YES|NO)
 3)     Enable/disable tracking of the keys for next command in OPTIN/OPTOUT modes.
 4) GETNAME
 5)     Return the name of the current connection.
 6) ID
 7)     Return the ID of the current connection.
 8) KILL <ip:port>
 9)     Kill connection made from <ip:port>.
10) KILL <option> <value> [<option> <value> [...]]
11)     Kill connections. Options are:
12)     * ADDR (<ip:port>|<unixsocket>:0)
13)       Kill connections made from the specified address
14)     * LADDR (<ip:port>|<unixsocket>:0)
15)       Kill connections made to specified local address
16)     * TYPE (NORMAL|MASTER|REPLICA|PUBSUB)
17)       Kill connections by type.
18)     * USER <username>
19)       Kill connections authenticated by <username>.
20)     * SKIPME (YES|NO)
21)       Skip killing current connection (default: yes).
22)     * ID <client-id>
23)       Kill connections by client id.
24)     * MAXAGE <maxage>
25)       Kill connections older than the specified age.
26) INFO
27)     Return information about the current client connection.
28) LIST
29)     Return information about client connections.
30) UNPAUSE
31)     Stop the current client pause, resuming traffic.
32) PAUSE <timeout> [WRITE|ALL]
33)     Suspend all, or just write, clients for <timeout> milliseconds.
34) SETNAME <name>
35)     Assign the name <name> to the current connection.
36) SETINFO <option> <value>
37) Set client meta attr. Options are:
38)     * LIB-NAME: the client lib name.
39)     * LIB-VER: the client lib version.
40) TRACKING (ON|OFF) [OPTIN] [OPTOUT] [NOLOOP]
41)     Control server assisted client side caching.
42) TRACKINGINFO
43)     Report tracking status for the current connection.
44) MIGRATE <client-id> <tid>
45)     Migrates connection specified by client-id to the specified thread id.
46) HELP
47)     Print this help.
```
