---
description: "Create, schedule, and restore manual and automatic backups for a Dragonfly Cloud data store."
sidebar_position: 8
---

import PageTitle from '@site/src/components/PageTitle';
import CloudBadge from'@site/src/components/CloudBadge/CloudBadge'

# Backups

<CloudBadge/>

<PageTitle title="Managing Backups | Dragonfly Cloud" />

## Overview

Dragonfly Cloud supports [manual on-demand backups](#manual-on-demand-backups) and
recurring [scheduled backups](#scheduled-backups).
To ease the process of migrating data, [importing Redis backups (RDB files)](#importing-redis-backups-rdb)
from a remote storage system is also supported.

Existing backups in your Dragonfly Cloud account can be [restored to an active data store](#restoring-from-backup)
at any time.

For Swarm (multi-shard) data stores see [cluster backup limitations](#swarm-multi-shard-backups).

## Manual On-Demand Backups

To create a manual on-demand backup, follow the steps below:

- Click the three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  in the data store row.
- Expand the **Backups** menu and select **Manual**, the backup drawer will open on the right.
- Enter a meaningful **Description** that will help you identify the backup later for restoration.
- Set the **Retention** period to the number of days after which the backup will be deleted automatically.
- Click **Create**.

View created backups under the [Account > Backups](https://dragonflydb.cloud/account/backups) tab.

## Scheduled Backups

To set a recurring scheduled backup, follow the steps below:

- Click the three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  in the data store row.
- Expand the **Backups** menu and select **Schedule**, the backup drawer will open on the right.
- Set the **Backup Policy** to **Enabled**, the **Schedule** options will appear.
- Select the day(s) of the week (or **Every Day**) and hours of the day (or **Every Hour**) to set when
  the scheduled backup should be created.
- Set the **Retention** period to the number of days after which the backup will be deleted automatically.
- Click **Apply**.

You can edit the backup schedule anytime.

## Restoring from Backup

To restore a backup in an existing data store, follow the steps below, **with caution**:

- ***CAUTION: This cannot be undone. It will clear all data in the data store and replace it with the backup.***
- Click the three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  in the row of the data store you would like to restore to.
- The **Restore Backup** drawer will open on the right.
- Make **100% sure you select the correct backup** from the dropdown.
- Click **Restore**.

## Swarm (multi-shard) Backups

Dragonfly Cloud supports backups for Swarm (multi-shard) data stores. A multi shard datastore backup
captures the full dataset distributed across all shards at the point in time the
backup was taken.

### Limitations

- **Shard count must match on restore**: The target data store must have the same number of shards
  as the data store at the time the backup was created. Restoring a cluster backup to a data store
  with a different shard count is not supported.
- **Shard distribution is enforced by the backup**: Data is partitioned across shards by hash slot ranges.
  When restoring, the slot distribution of the target data store is overwritten to match the shard
  distribution recorded in the backup. The target data store will reflect the original slot layout
  after the restore completes.
- **Swarm backups cannot be restored to a single-shard data store**: A backup taken from a
  multi-shard swarm data store cannot be restored to a single-shard (non-clustered) data store.
  The reverse is supported — a single-shard backup can be restored to a swarm data store.

## Viewing and Deleting Backups

- You can view all backups under the [Account > Backups](https://dragonflydb.cloud/account/backups) tab.
- To delete a backup, click the three-dot
  menu (<svg xmlns="http://www.w3.org/2000/svg" height="24px" viewBox="0 -960 960 960" width="24px" fill="#e8eaed"><path d="M480-160q-33 0-56.5-23.5T400-240q0-33 23.5-56.5T480-320q33 0 56.5 23.5T560-240q0 33-23.5 56.5T480-160Zm0-240q-33 0-56.5-23.5T400-480q0-33 23.5-56.5T480-560q33 0 56.5 23.5T560-480q0 33-23.5 56.5T480-400Zm0-240q-33 0-56.5-23.5T400-720q0-33 23.5-56.5T480-800q33 0 56.5 23.5T560-720q0 33-23.5 56.5T480-640Z"/></svg>)
  in the backup row and click **Delete**.

## Importing Redis Backups (RDB)

You can import Redis backups (RDB files) to Dragonfly Cloud from a remote storage system.
Once imported, the backup will be visible under the [Account > Backups](https://dragonflydb.cloud/account/backups)
tab and will be available for restoration.

To import a Redis backup, follow the steps below:

- Navigate to the [Account > Backups](https://dragonflydb.cloud/account/backups) tab.
- Click on the **+Import RDB** button.
- Enter a meaningful **Description** that will help you identify the backup later for restoration.
- Set the **Retention** period to the number of days after which the imported backup will be deleted automatically.
- Enter the HTTP **Source URL** of the RDB file to import.
- Chose the **Target Cloud** to import to, must match the cloud of the data store you want to restore to.
- Chose the **Target Region** to import to, preferably match the region of the data store you want to restore to.
- Click **Import**.
- Once the backup is visible in status **Ready**, you can restore it to a data store as
  described [above](#restoring-from-backup).

### Compressed RDB Files (`.gz`)

- RDB files compressed with gzip are supported. To import one, make sure the **Source URL** path ends with the
  `.gz` suffix (for example, `https://example.com/dump.rdb.gz`).
- The file is decompressed automatically during import, so there is no need to decompress it beforehand.
- For signed URLs, the `.gz` suffix must be part of the object path, not only of the query string.

### RDB File Accessibility

- The imported RDB file URL must be publicly accessible via HTTP(S) over the internet.
- It is most secure to use a signed URL with a short expiration time to import the RDB file.
- See [AWS S3 presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/ShareObjectPreSignedURL.html)
  or [Google Cloud Storage signed URLs](https://cloud.google.com/storage/docs/access-control/signed-urls)
  for more information.
- Otherwise, you can generate a long random URL and delete the file after import to ensure security.
