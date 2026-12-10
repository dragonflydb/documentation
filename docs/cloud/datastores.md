---
description: "Create, configure, and connect to a Dragonfly Cloud data store."
sidebar_position: 2
---

import PageTitle from '@site/src/components/PageTitle';
import CloudBadge from '@site/src/components/CloudBadge/CloudBadge'

# Data Stores

<CloudBadge/>

<PageTitle title="Data Stores | Dragonfly Cloud" />

## Overview
A [Dragonfly Cloud](https://dragonflydb.cloud/) data store represents an endpoint for storing and retrieving in-memory
data, which is compatible with Redis (RESP2 and RESP3) and Memcached protocols. The endpoint is a fully managed
service that is backed by one or more [Dragonfly](https://github.com/dragonflydb/dragonfly) server instances.
The data store can be accessed from the public internet or over a private network.

On this page, you will find information on how to create, configure, and connect to a Dragonfly Cloud data store.

## Creating a Data Store

- To create a data store, on the **Data Stores** tab,
  click the [+Data Store](https://dragonflydb.cloud/datastores/new) button.
- The minimum configuration consists of **Name**, **Cloud Provider**, **Cloud Region**, **Memory Size**, and **Compute Tier**.
- The following cloud providers are supported:
    - Amazon Web Services (AWS)
    - Google Cloud Platform (GCP)
    - Microsoft Azure
- **Cluster Mode**
    - **Emulated Single-Shard**:
      When this mode is selected, Dragonfly Cloud provisions and manages
      a single-shard (standalone) vertically scalable data store.
    - **Dragonfly Swarm Multi-Shard**:
      When this mode is selected, Dragonfly Cloud provisions and manages
      a multi-shard distributed data store, which is both vertically and horizontally scalable.
    - For more details, please refer to the [cluster mode](#cluster-mode) section.
- **Memory Size** and **Compute Tier** specify the provisioned memory size and the CPU-to-memory ratio for the data store.
  Available tiers are:
    - **Standard**: This tier is suitable for moderate to high workloads.
      It provides a balanced CPU-to-memory ratio.
    - **Enhanced**: This tier is suitable for workloads that require more compute resources.
      It provides **2x the CPU** for the same amount of provisioned memory compared to the **Standard** tier.
    - **Extreme**: This tier is suitable for workloads that require extremely high compute resources.
      It provides **4x the CPU** for the same amount of provisioned memory compared to the **Standard** tier.
- For network bandwidth limits, please refer to the [network bandwidth](./bandwidth.md) section.
- **Note** -> **Cloud Provider** and **Cloud Region** can **NOT** be modified once the data store is created.
- **Note** -> **Cluster Mode** can **NOT** be modified once the data store is created.
- **You can modify the data store memory size and compute tier later to easily scale up or down.** See [Updating the Data Store Configuration](#updating-the-data-store-configuration).

### Advanced Configurations

- By default, the data store will be configured with a **public network**, **TLS**, and an auto-generated **passkey**,
  meaning you can securely connect to it from anywhere over the public internet.
- To create a data store with a **private network**, see [security](#security), [networks](./networks.md),
  and [peering connections](./connections.md).
- By default, the data store will consist of a single Dragonfly server instance.
  To create a highly available data store, read more about [high availability](#high-availability) below.


### Connection Details & Data Store Status

- Once the data store is created, clicking the data store row will open a drawer with the data store configuration,
  including the auto-generated passkey and a Redis-compatible **Connection URI**.
- Once the data store's **Status** becomes **Active**, you can try accessing it with Redis CLI,
  for instance, `redis-cli -u <CONNECTION_URI> PING`.
  Read more information on [how to connect to the data store](./connect/redis-clients.md) below.

### Updating the Data Store Configuration

- To update the data store configuration, click the three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  in the data store row and then select **Edit**.
- **Dragonfly Cloud performs data store updates with zero downtime for Swarm (cluster mode) and near zero downtime (typically under 5 seconds) for single master data stores**.

### Automatic Updates

#### Pausing Automatic Updates

You can temporarily exclude a data store, or all data stores in your account, from automatic Dragonfly version rollouts.
Updates that have already started will complete, and you can still update versions manually.
Changing these settings requires permission to update data stores.

To pause automatic updates for one data store:

1. On the **Data Stores** page, open the three-dot menu in the data store row.
2. Select **Maintenance** -> **Automatic Updates**.
3. Set **Automatic Updates** to **Paused** and choose a future date and time under **Paused Until**.
4. Click **Update**.

To pause automatic updates for all data stores in an account:

1. Open the account menu in the upper-right corner and select **Settings**.
2. Set **Automatic Updates** to **Paused** and choose a future date and time under **Paused Until**.
3. Click **Update**.

The selected time is shown in your configured time zone. Once the pause expires, the affected data stores
are eligible for automatic rollouts again. To end a pause earlier, return to the same settings, select **Active**,
and click **Update**.

Account-wide and individual data store pauses are independent. If both apply to a data store, it remains
excluded from automatic rollouts until both pauses have expired or been cleared. Setting one scope to **Active**
does not clear a pause at the other scope.

#### Canary Data Stores

You can prioritize a data store in automatic Dragonfly version rollouts by selecting **Canary** in its
**Maintenance** -> **Automatic Updates** settings. DEV-tier data stores are also prioritized.

Changes to **Canary** affect pending rollouts, not updates that have already started. A paused data store
remains excluded from automatic rollouts even if it is marked as a canary.

---

## Cluster Mode

Dragonfly Cloud offers the following cluster modes to satisfy your scaling needs.

### Emulated (Single-Shard)

A single-shard Dragonfly data store is capable of handling significantly large in-memory data sizes and high
QPS (queries per second) normally comparable to what a Redis Cluster typically supports.
This mode simplifies the migration process from either a Redis standalone instance or a Redis Cluster to a
single-shard Dragonfly data store, which can scale vertically.
Some key points to keep in mind when you choose a single-shard Dragonfly data store:

- Regular standalone Redis client libraries can be used.
- Redis Cluster client libraries can be used.
- Single-shard data stores scale vertically—up to 600GB of in-memory data with millions of QPS.

### Dragonfly Swarm (Multi-Shard)

Dragonfly Swarm is the managed version of [Dragonfly Cluster](../managing-dragonfly/cluster-mode.md#multi-shard-cluster).
It is designed to scale both vertically and horizontally, offering **practically unlimited capacity**.
Dragonfly Swarm automatically configures the optimal number of shards based on the amount of memory you provision.
To interact with a Dragonfly Swarm data store, client libraries you use must support the Redis Cluster protocol.
Some key points to keep in mind when you choose a Dragonfly Swarm data store:

- Only Redis Cluster client libraries can be used. See [connecting with Redis clients](./connect/redis-clients.md) for more details.
- You can also add replica(s) for primary nodes within a Dragonfly Swarm cluster. By doing so, each shard becomes highly available.
  In the meantime, you can leverage these replicas to scale read traffic even further. **Read replicas** are enabled for
  Dragonfly Swarm clusters by default. Learn how to [configure your clients here](./connect/redis-clients.md).
- Multi-shard data stores scale both vertically and horizontally—up to 15TB of in-memory data with tens of millions of QPS.
- If your workload requires more than 15TB of memory, please contact support.

After creating a Swarm data store, use the [Cluster menu](./cluster-management.md) to view migrations and configure memory balancing and controller limits.

## Security

Dragonfly Cloud supports using both public and private networks for data access.

### Public Network {#public-endpoint}

- With a public network, you can connect to the data store from anywhere over the internet.
- To protect your data store from unauthorized access,
  public networks are default with **TLS** and **passkey** enabled.
- **TLS** has some performance impact, so it can be disabled. **But it is highly recommended to leave it enabled**.
- **Passkey** is mandatory and cannot be disabled for public networks.

### Private Network {#private-endpoint}

- Private networks provide **better security**, **better performance**, and **lower latency** as the data transports
  to and from the data stores over private networks and not via the public internet.
- Using a private network also **reduces data transfer costs** applied by the cloud provider.
- In order to create a data store with a private network, **you must first create a [private network](./networks.md)**.
- Once you have created a private network, you can select it in the **Network** dropdown
  when creating a new data store.
- **TLS** and **passkey** are disabled by default for data stores with a private network but can be enabled.

**Tip:** In order to completely avoid data transfer charges, place your data store in the same availability zone (AZ)
as your application. See [high availability](#high-availability) for specifying the data store availability zone.

### IP Allowlist {#ip-allowlist}

You can restrict which client IP addresses are allowed to connect to a data store.

- New data stores accept connections from any address (`0.0.0.0/0`).
- To change the allowlist, click the data store three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  then select **Access** -> **IP Allowlist**.
- Click **Add IP/CIDR** to add an IPv4 address (e.g., `203.0.113.10`) or CIDR block (e.g., `10.0.0.0/16`), then click **Update**.
  IPv6 addresses are not supported.

## Durability & High Availability

### Eviction Policy

Eviction policy controls the behavior of a data store when it reaches its memory limit.

- **No Eviction:** items are never evicted, and out-of-memory errors are returned to the client
  when the data store is full.
- **Cache:** The data store behaves as a cache and automatically evicts items to free space for new writes
  when the data store is full. Dragonfly has only one cache eviction policy, which you can read more about
  [here](https://www.dragonflydb.io/blog/dragonfly-cache-design).

To choose the eviction policy, expand the **Durability & High Availability** section and select the desired policy.
Make sure to save the changes by creating a new data store or updating an existing one.

### High Availability

By default, the data store will consist of a single Dragonfly server. This means that in case of software failures,
hardware failures, or cloud zone outages, the data would be lost, and the data store could be completely unavailable.

To increase the availability of your data store, you can configure it to be deployed in up to three different zones:
**one primary/master zone and up to two replica zones**. Dragonfly Cloud automatically detects failures
and performs failover to an available replica when the primary is unavailable.
To add one or more replicas to your data store:

- Expand the **Durability & High Availability** section.
- Click on the **+Add Replica** button and select the zone for the replica.
- You can select the same zone as the primary or a different zone.
- When selecting a different zone, inter-zone data transfer costs may apply.
- You can update the number of replicas of a data store. See [Updating the Data Store Configuration](#updating-the-data-store-configuration).
- You can update the primary/replica zones of a data store. See [Updating the Data Store Configuration](#updating-the-data-store-configuration).

**Tip:** You can select a zone for the data store primary instance, and you should
select the same zone as your application to avoid data transfer costs.

## Specializations

Dragonfly is designed from the ground up to provide a seamless, highly efficient, and blazingly fast alternative to
Redis. Our mission is to enhance the performance of projects that rely on in-memory data stores without having to
compromise on reliability or ease of use. Being a drop-in replacement for Redis, Dragonfly can be integrated into any
project that utilizes Redis as its backend in-memory store. Dragonfly Cloud pushes this further by automatically
providing the most suitable server configuration(s) for your workload when you select a specialization.

- **BullMQ:** Enable this for running [BullMQ](https://bullmq.io/) workloads.
  This requires you to apply the hashtag syntax to the queue names as described [here](/docs/integrations/bullmq.md).
  If that is not possible for your application, please contact support.
- **Memcached:** Enable this for running Memcached workloads. Memcached protocol will be enabled on port `6371`.
  Note that authentication is not supported for Memcached, so it can only be enabled for data stores
  with a [private network](#private-endpoint).
- **Sidekiq:** Enable this for running [Sidekiq](https://sidekiq.org/) workloads,
  [read more](/docs/integrations/sidekiq.md).
- **SSD Data Tiering:** Extends data store capacity X8 with SSD, for example, a 50GB memory data store has 400GB capacity.
  SSD data tiering offloads large string values, keys and small values are kept in memory.
  SSD data tiering is currently supported on AWS and GCP and requires Enhanced Compute tier or supported BYOC instance family.
  Support for more data types is coming soon.

---

## Connecting to a Data Store

After the data store's **Status** changes to **Active**, it is ready for
connection. For detailed instructions on connecting, see [connecting with Redis clients](./connect/redis-clients.md).

## ACL Rules

You can leverage [Dragonfly's built-in support for ACLs](https://www.dragonflydb.io/docs/category/acl) to control access
to your data stores within Dragonfly Cloud. Each Dragonfly Cloud data store is created with a default ACL rule
that allows all commands for the `default` user:

```text
USER default ON >pmn4p0ssrbbl ~* +@ALL
```

- To modify the data store ACL rules, click the data store three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  then select **Access** -> **ACL Rules**.
- An editor drawer for ACL rules will open where you can add, modify, or delete ACL rules.
- ***CAUTION: Altering ACL rules can potentially disrupt access for current users. It is always recommended to test ACL
  rules on a test data store before applying them to a production data store.***

### Rotating Data Store Passkey

Here is a recipe to rotate the passkey for a data store, since it is part of the ACL rules:

- Modify the default ACL rule to something like: `USER default ON >myoldpass >mynewpass ~* +@ALL`.
- Verify you can now authenticate with both the old and new passkeys.
- Migrate all consumers to authenticate with the new passkey.
- Modify the default ACL rule to only include the new passkey: `USER default ON >mynewpass ~* +@ALL`.
- Verify you can no longer authenticate with the old passkey.
- ***CAUTION: Altering ACL rules can potentially disrupt access for current users. It is always recommended to test ACL
  rules on a test data store before applying them to a production data store.***

## Microsoft Entra ID Integration

Connect Microsoft Entra ID to Dragonfly Cloud by registering an application in Azure and adding it as an identity provider.
Configure the Azure application first, then create the identity provider and a data store that uses it.

- Microsoft Entra ID authentication is available only for data stores on **Microsoft Azure**.
- It must be selected when the data store is created and cannot be enabled or disabled afterwards.
- Data stores that use Microsoft Entra ID authentication do not have a passkey.
  Clients authenticate with an Entra ID access token instead.

### Configure Azure

1. In the [Azure portal](https://portal.azure.com/), search for **App registrations** and click **New registration**.
2. Enter a descriptive **Name** and set **Supported account types** to **Accounts in this organizational directory only (Single tenant)**.
   Click **Register**.
3. Navigate to **Expose an API** in the application's left sidebar and enable the **Application ID URI**.
   Keep the default URI assigned by Azure. Copy and store this value to use when setting the scope of your token.
4. Navigate to **Manifest** in the left sidebar and change `requestedAccessTokenVersion` from `null` to `2`.
   This configures the application to use Microsoft's version 2 access tokens, the JSON Web Token (JWT) format expected by Dragonfly Cloud.
   Click **Save**.
5. In **Token configuration**, add a groups claim to the access token. Select all group types and check that the Group ID
is selected under **Customize token properties by type**. Click **Save**.
6. In the Azure portal, go to **Enterprise applications** and select the application.
   Check that the required users have access to the application.
7. Return to the app registration and navigate to **Overview** in the left sidebar.
   Under **Essentials**, copy the **Directory (tenant) ID** and **Application (client) ID**.
   You will use these values when configuring Dragonfly Cloud.

### Configure Dragonfly Cloud

1. Navigate to **Access > Identity Providers** in Dragonfly Cloud.
2. Click **+ Identity Provider**.
3. Enter a meaningful **Name** for the provider, along with the **Tenant ID** (Directory (tenant) ID) and **Client ID**
   (Application (client) ID) copied from Azure.
4. In **Group Mappings**, map each Entra group ID to a Dragonfly ACL username. You will use this mapped username in the
   data store's ACL rule.
5. Click **Save provider** to create the identity provider.

You can register multiple identity providers (for example, one per Entra tenant, or separate ones for human and service identities).
A token is accepted if any of your account's identity providers validates it.
Deleting an identity provider can cause new connections to Entra-enabled data stores to fail.

### Create a Data Store

1. On the **Data Stores** tab, click the [+Data Store](https://dragonflydb.cloud/datastores/new) button and
   configure the data store as described in [Creating a Data Store](#creating-a-data-store).
2. Under **Security**, select **Microsoft Entra ID**.
3. Under **ACL Rules**, add a rule using the Dragonfly ACL username from the group's **Group Mappings** in step 4 of
   [Configure Dragonfly Cloud](#configure-dragonfly-cloud). The username after `USER` must match the mapped username
   exactly; do not use the Entra group ID here.

   ```text
   USER my-group ON ~* &* +@ALL
   ```

4. Create the data store to apply the configuration.

### Connect to a Data Store

One way to connect to an **Active** data store is with Azure CLI and Redis CLI.
Sign in to Azure CLI as the ACL identity, then replace `<application-id>` with your Azure **Application (client) ID**
and `<datastore-id>` with your data store ID:

```bash
TOKEN=$(az account get-access-token --scope "api://<application-id>/.default" --query accessToken -o tsv)
redis-cli -h <datastore-id>.dragonflydb.cloud -p 6385 --pass "$TOKEN" --tls
```

## Maintenance Window

A maintenance window controls when Dragonfly Cloud can start scheduled software updates for an existing data store.
By default, the window is set to **Anytime**, which lets Dragonfly Cloud apply updates according to its rollout schedule.
You can still make manual configuration changes outside the maintenance window.

1. On the **Data Stores** tab, open the three-dot menu in the row for your data store and choose **Maintenance > Window**.
2. In **Maintenance Window**, select **Custom**. Switching from **Anytime** sets a weekly window that lasts one hour.
3. Select a **Weekday** and **Hour (UTC)**. For example, a one-hour window starting at **02:00 UTC** on **Sunday**
   allows scheduled updates to start between 02:00 and 03:00 UTC each Sunday. The drawer shows a preview of the
   start time in your preferred time zone.
4. Click **Update**.

To remove the restriction, select **Anytime** and click **Update**. The **Development** compute tier supports only **Anytime**.

## Tags

Tags are key/value pairs you can attach to a data store to organize it, for example `env=prod` or `team=payments`.
Tags can also be used to [scope API keys](./access-permissions/api-keys.md#scoping-a-key-to-tagged-data-stores).

- To add tags when creating a data store, expand the **Tags** section of the data store form.
- To edit tags of an existing data store, click the data store three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  then select **Maintenance** -> **Tags**.
- To filter the data store list by tag, use the **Tags** filter on the **Data Stores** tab. Tags are shown as `key=value`.
- Tag keys must start with a letter. Keys and values may contain only letters, digits, hyphens (`-`), and underscores (`_`),
  and can be up to 63 characters long. Values may be empty.
- The following keys are reserved and cannot be used:
  `customer_id`, `datastore_id`, `shard_id`, `node_id`, `network_id`, `account_id`, `owner`, `df-version`.

## Pricing & Support

- See more information about Dragonfly Cloud pricing [here](./billing/pricing.md).
- See more information about Dragonfly Cloud support plans [here](./support.md).
