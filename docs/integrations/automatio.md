---
sidebar_position: 1
description: Automatio
---

# Automatio

## Introduction

[Automatio](https://automatio.ai) is a hosted AI agent for automation, coding and research that you work with in a chat. With the connection URI of a Dragonfly data store, the agent can save its results there, list keys, read them back and set expiry times.

The agent works from a project, which is a small Linux computer of its own. It uses a standard Redis client there, such as `node-redis`. Automatio has no built-in Dragonfly connector.

## TL;DR

1. Add an ACL user to your Dragonfly Cloud data store that can only use keys with one prefix.
1. Save its connection URI in Automatio as `DRAGONFLY_URL`.
1. Ask the agent in a chat, and give its project that key when it asks.

## Running Automatio with Dragonfly

### 1. Create a data store

Create a data store in [Dragonfly Cloud](../cloud/datastores.md). The project runs on Automatio's servers, so the data store needs a public network. A Dragonfly instance on your own computer or in a private network can't be reached.

### 2. Add a user for the agent

The `default` user can run every command on every key. Create a second user that is limited to one key prefix:

1. In the data store's three-dot menu, select **Access**, then **ACL Rules**.
1. Add these two rules, each with **Add Rule**. Use the current passkey of the data store in the first one, and a new long password of letters and digits in the second one:

   ```text
   USER default ON ><PASSKEY> ~* +@ALL
   USER automatio ON ><PASSWORD> ~automatio:* +@READ +@WRITE +@KEYSPACE +@CONNECTION -@DANGEROUS
   ```

1. Click **Update**.

:::warning

The editor can be empty although the `default` user exists. If you save only the second rule, the `default` user is turned off and your other clients can't sign in any more. Read more about [ACL rules](../cloud/datastores.md#acl-rules).

:::

The connection URI of the new user has this form. Take the host and the port from the **Connection Details** of the data store:

```text
rediss://automatio:<PASSWORD>@<HOST>:<PORT>
```

### 3. Save the connection URI in Automatio

1. Create an [Automatio account](https://automatio.ai), or sign in.
1. Open **Integrations** and then the **API Keys** tab.
1. Click **Add API Key**, name it `DRAGONFLY_URL` and paste the connection URI.

Don't paste the URI into the chat, because everything in a chat is saved.

### 4. Run a first task

1. Start a new chat and send this message:

   ```text
   Connect to my Dragonfly data store (Dragonfly speaks the Redis protocol, use a standard
   Redis client; the connection URL is in my saved key DRAGONFLY_URL). Save these three
   products as hashes under automatio:product:<id> with name, price and stock: 101 Desk lamp
   39 12, 102 Office chair 189 4, 103 Notebook 6 250. Add a sorted set automatio:by-price,
   and a note automatio:note with the text hello that expires after one hour. Then list the
   keys that start with automatio:, read everything back and show it to me in a table with
   the time the note has left.
   ```

1. The agent creates a project and asks for the key. In the project panel, open **Project** and then **Environment variables**.
1. Select `DRAGONFLY_URL`, click **Save**, then **Restart now**.
1. Write `go on` in the chat. The agent writes the keys and shows what it read back.

### 5. Check the result

Connect with `redis-cli -u <CONNECTION_URI>` and look at the keys:

```shell
dragonfly> HGETALL automatio:product:101
1) "name"
2) "Desk lamp"
3) "price"
4) "39"
5) "stock"
6) "12"

dragonfly> ZRANGE automatio:by-price 0 -1 WITHSCORES
1) "103"
2) "6"
3) "101"
4) "39"
5) "102"
6) "189"
```

For the next task with this data store, stay in the same chat.

## What you can do

- **Keep results for your own apps.** The agent writes what it found as hashes, sorted sets or strings, and your app reads them with any Redis client.
- **Save data for a limited time.** Ask for an expiry time, and Dragonfly removes the key on its own.
- **Look into a data store.** Ask which keys exist under a prefix, what they hold and how long they have left.

## Limitations

- Everyone you invite to the project can read the connection URI inside it.
- When you ask the agent to change or delete a key, it can do so without a separate confirmation. The ACL rule above keeps it to `automatio:*`.
- A user that is limited to a key prefix still sees the names of other keys in the reply of `SCAN`. It can't read or change them.
- To remove the access, delete the `automatio` rule in **ACL Rules** and keep the `default` rule. Then delete `DRAGONFLY_URL` in Automatio.

## Useful Resources

- Automatio [Homepage](https://automatio.ai) and [Documentation](https://automatio.ai/docs).
- [ACL rules in Dragonfly Cloud](../cloud/datastores.md#acl-rules)
- [Connecting with Redis clients](../cloud/connect/redis-clients.md)
