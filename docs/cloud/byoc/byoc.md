---
description: Learn how Dragonfly Cloud BYOC keeps your data plane in your own cloud account while Dragonfly manages operations.
sidebar_position: 1
slug: /cloud/byoc
---

import PageTitle from '@site/src/components/PageTitle';
import CloudBadge from'@site/src/components/CloudBadge/CloudBadge'

# Bring Your Own Cloud (BYOC)

<CloudBadge/>

<PageTitle title="BYOC | Dragonfly Cloud" />

## Overview

Dragonfly Cloud BYOC gives you the same managed Dragonfly Cloud experience while provisioning and operating the data plane in your own cloud account.

With BYOC:

- **Your data stays in your environment**. Dragonfly servers and backup storage run in your cloud account.
- **Dragonfly still operates the service**. The Dragonfly Cloud control plane manages provisioning, updates, and ongoing operations.
- **You retain network and compliance control**. The deployment model fits organizations that need tighter ownership over cloud resources and data residency.
- **You can use existing cloud commitments and discounts**. This can improve cost efficiency compared to fully hosted deployments.

The Dragonfly Cloud control plane runs in the Dragonfly Cloud account, while the data plane runs in your cloud account.

If you are interested in Dragonfly Cloud BYOC, please [contact us](https://www.dragonflydb.io/request-demo) to start a proof-of-concept.

## Supported Cloud Providers

Dragonfly Cloud BYOC currently supports:

- **Amazon Web Services (AWS)**
- **Google Cloud Platform (GCP)**

## Architecture

Dragonfly Cloud BYOC separates management from workload execution:

- The **control plane** stays in Dragonfly Cloud and is responsible for orchestration and service management.
- The **data plane** runs in your cloud account and includes the Dragonfly instances and backup storage.
- Each managed instance runs a **Dragonfly Cloud agent** that establishes an encrypted outbound tunnel back to the control plane.

Because the agent initiates the connection, **you do not need to allow inbound internet access** to your Dragonfly instances for routine management.

## What Gets Deployed in Your Cloud Account

Dragonfly Cloud provisions the following in your cloud account (AWS or GCP):

- **Virtual machines**: Dragonfly instances run on virtual machines (Amazon EC2 on AWS, Compute Engine on GCP). BYOC on GCP does not use Kubernetes (GKE).
- **Persistent disks** attached to those virtual machines.
- **Networking**: networks, subnets, firewall rules, and VPC peering connections for the [networks](../networks.md) you create in Dragonfly Cloud.
- **Backup storage**: cloud storage buckets (Amazon S3 on AWS, Cloud Storage on GCP) that hold your backups.

Dragonfly Cloud creates and manages these resources through the access role described below.

On GCP, the onboarding Terraform template, which you run, also creates a **data plane service account** that the Dragonfly VMs run as. Its custom role only grants access to backup storage. Dragonfly Cloud's access role does not include permission to create service accounts.

## Prerequisites

Before onboarding, prepare the following:

- A cloud account (AWS) or project (GCP) for BYOC workloads. Dragonfly recommends a dedicated one.
- Permission to create IAM roles, service accounts, and role bindings in that account or project, so you can run the onboarding template.
- On GCP, the **Compute Engine** and **Cloud Storage** APIs enabled in the project.
- Enough quota for the VMs, disks, and networks Dragonfly Cloud needs to provision. Quotas vary by region and machine type; request increases ahead of time if you plan large data stores.
- A region supported by Dragonfly Cloud for your cloud provider. See [Networks](../networks.md) for the regions you can select, or [contact us](https://www.dragonflydb.io/request-demo) to confirm a specific region.

## Access Model

To let Dragonfly Cloud manage resources in your cloud account, you create a role with limited permissions and register it in the Dragonfly Cloud console.

- Dragonfly Cloud assumes this role only when it needs to provision or manage BYOC resources.
- The role follows the **principle of least privilege**.
- For AWS:
    - Access is limited to resources tagged as `owner: dragonfly-cloud`.
    - Role assumption is protected with a **shared secret**, so only your Dragonfly Cloud BYOC account can use it.

- For GCP:
    - The Terraform template creates two custom IAM roles **in your project only** (not at the organization level) and grants the first to Dragonfly Cloud's service accounts.
    - **`dragonflyByoc`** lets Dragonfly Cloud manage the data plane. It includes permissions to:
        - Create, inspect, stop, reset, and delete Compute Engine VM instances and disks, and set their labels, metadata, tags, service account, and deletion protection.
        - Create, inspect, and delete VPC networks, subnetworks, and firewall rules, and add or remove VPC peering.
        - Create, inspect, list, and delete Cloud Storage buckets and the objects in them (used for backups).
        - Read project metadata and machine types.
    - **`dragonflyDataPlaneStorage`** is granted to the `prodv2-data-plane-instance` service account that the Dragonfly VMs run as. It only allows reading, writing, listing, and deleting backup objects, and reading bucket metadata.
    - Dragonfly Cloud is also granted `roles/iam.serviceAccountUser` on the data plane service account only, so it can attach that account to the VMs it creates.
    - The roles contain no IAM administration permissions, and nothing is granted outside the project you register.

You can review the exact permissions in the public onboarding templates:

- AWS CloudFormation: [customer_role.yaml](https://prodv2-control-plane-byoc-public.s3.us-east-1.amazonaws.com/customer_role.yaml)
- GCP Terraform: [main.tf](https://prodv2-control-plane-byoc-public.s3.us-east-1.amazonaws.com/main.tf)

For stricter isolation, Dragonfly recommends using a **dedicated cloud account or project** for BYOC workloads.

## Security and Operations

Dragonfly Cloud BYOC is designed to keep operational access narrow and auditable.

### Control Plane Access

The Dragonfly Cloud agent on each instance provides the secure communication path back to the control plane. This connection is encrypted and initiated from your environment.

### Operations Team Access

When operational access is required, the Dragonfly Cloud agent exposes a pseudo-SSH server over the same secure tunnel. Each such session is logged for audit purposes.

### Telemetry

Each instance also runs a telemetry agent that sends metrics and logs over TLS to an authenticated endpoint in the Dragonfly Cloud control plane.

### Backups

Backups are stored in cloud storage buckets in your cloud account, so both the serving layer and the backup data remain under your cloud ownership.

## Shared Responsibility Model

In a BYOC deployment:

- **Dragonfly Cloud is responsible** for delivering the managed service, including provisioning workflows, operations, and service reliability, subject to the [Dragonfly Cloud SLA](https://www.dragonflydb.io/sla).
- **You are responsible** for maintaining the required access to your cloud account and ensuring sufficient quotas and limits for the resources that Dragonfly Cloud needs to provision.

## SLA

BYOC data stores are covered by the [Dragonfly Cloud SLA](https://www.dragonflydb.io/sla), with an uptime target of **99.95%** for Multi AZ HA data stores.

The SLA applies only while Dragonfly Cloud keeps the access it needs to operate, manage, and monitor your data stores. This means the IAM role, permissions, and resources created by the BYOC onboarding template must stay in place and unmodified, including security groups and firewall rules that Dragonfly Cloud manages. If this access is impaired, SLA obligations and service credits are suspended until access is fully restored. See section 3.4 of the SLA for the full terms.

## Support

BYOC support is provided under the Dragonfly Cloud [support plans](../support.md). To confirm which plan applies to your BYOC deployment, [contact us](https://www.dragonflydb.io/request-demo).

## Billing

BYOC billing has two parts:

- **Cloud infrastructure**: your cloud provider bills you directly for the virtual machines, disks, networking, and storage that run in your account, based on actual consumption. Your existing cloud commitments and discounts apply.
- **Dragonfly Cloud service fee**: Dragonfly bills you separately for the managed service. BYOC pricing is different from the [standard Dragonfly Cloud pricing](../billing/pricing.md), so [contact us](https://www.dragonflydb.io/request-demo) for a quote and an indicative breakdown of infrastructure and service costs for your workload.

## Onboarding

Onboarding starts with your contract. Contact us to get started. Once the contract is in place, the Dragonfly team enables BYOC and shares the onboarding template. You run it in your cloud account or project and register the resulting role in the Dragonfly Cloud console. After that, you can create data stores as described below.

## Compliance and HIPAA

BYOC keeps your data and backups in your own cloud account, which helps you meet data residency and compliance requirements. A Business Associate Agreement (BAA) for HIPAA workloads is available for BYOC deployments only. [Contact us](https://www.dragonflydb.io/request-demo) to request one.

Responsibilities are shared:

- **Dragonfly Cloud** operates the service and control plane, and manages the data plane through the limited access role.
- **You** own and secure your cloud account, including the account's IAM, network connectivity to your applications, quotas, and keeping the Dragonfly access role in place.

## Creating BYOC Data Stores

The user experience for BYOC data stores is the same as for non-BYOC private endpoint deployments.

1. Create a [network](../networks.md) for your data stores.
2. Create a [data store with a private endpoint](../datastores.md#private-endpoint) in that network.
3. Connect that network to your application environment through [peering connections](../connections.md).

This keeps data traffic on private networking paths while preserving the standard Dragonfly Cloud workflow for managed deployments.

## When to Choose BYOC

BYOC is the ideal deployment model if your organization requires:

- **Strict data residency or compliance controls** that mandate all workloads remain entirely within your own cloud boundary.
- **Private networking restrictions** where VPC peering with a Dragonfly-managed cloud account is impossible.
- **Managed service experience** that allows Dragonfly to manage the software lifecycle without you relinquishing ownership of the underlying infrastructure.
- **Optimized cloud cost alignment** by leveraging your existing enterprise discounts, cloud spend commitments, or specific procurement workflows.

## Getting Started
To evaluate Dragonfly Cloud BYOC for your environment, email [support@dragonflydb.io](mailto:support@dragonflydb.io) or [request a demo](https://www.dragonflydb.io/request-demo).
