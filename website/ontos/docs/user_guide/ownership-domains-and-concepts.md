---
sidebar_position: 3
---

# Ownership, Domains and Concepts

Ontos lets you record who owns an asset, which domain it belongs to, and which business concepts it links to, and some of these can be recorded in more than one place. This page says which place the platform reads for each purpose, what the other places do, and how to handle data entered in them.

:::tip
Use the paths in the **Use this** column. Notifications, approvals, filters, maturity rules and Unity Catalog tags read those paths. The other places are displayed or stored, but the platform does not act on them.
:::

## Summary

| Concern | Use this | Not used for governance |
| --- | --- | --- |
| Who owns an asset | Business owners, assigned in the **Ownership** panel | The **Owner** field of the asset type, and the *has owner* relationship |
| Which domain an entity belongs to | The domain selector (one primary domain, plus optional additional domains) | The *belongs to domain* relationship |
| Which business concepts an entity links to | **Linked business concepts** (semantic links) | The *has semantic concept* relationship |

For data products, access works differently from ownership. Published products, whose lifecycle stage is in the *Active* or *Deprecated* stage category, are visible to everyone. This includes custom stages in those categories. Other products are visible to admins and to their draft owner, the members of their owning team, and the members of their project. Business owners do not change this.

## Ownership

Ontos has three ownership-related values for an asset.

- **Owner field.** Every asset type inherits an *Owner* text field from the Ontos ontology. Its value is saved with the asset's other properties and appears in the create and edit form and in the Properties card. No built-in notification, approval, filter, maturity rule or search reads it.
- **Business owners.** Assigned in the **Ownership** panel on the asset page, each with a business role. This is the value the platform reads for the purposes listed below.
- **Has owner relationship.** The ontology defines a *has owner* relationship that points to an Ownership record. Creating it adds a link to the relationship graph. It does not assign a business owner.

Business owners drive the following:

- **Notifications and approvals.** A step that addresses the asset's owner sends to its active business owners whose role is named *Owner* or *Data Owner* (case-insensitive). Business owners with other roles are not notified. Check that your business roles use one of these names.
- **Owner filter.** The asset list can be narrowed to assets where a user is an active business owner, whatever the role.
- **Maturity.** The "Owner is known" maturity rule passes when an asset has at least one active business owner.

Business owners do not grant access. Asset access is controlled by the `assets` permission. Assigning and removing business owners requires the `business-owners` permission.

**When both are set.** The Owner field and the business owners are independent. The Owner field can name someone who is not a business owner, and the reverse is also possible. The asset page shows both, and Ontos does not sync them or warn when they differ. Notifications and approvals never use the Owner field. The `owner` value in an asset's entity data is its first active business owner.

## Domains

- An entity has one **primary domain** and any number of **additional domains**, set with the domain selector. Domains drive browsing, filters and search.
- The primary domain is sent to Unity Catalog as the `data_domain` tag. Additional domains go out as numbered tags.
- Approval steps that ask for the **domain owner** send to the active business owners of the entity's primary domain. If the entity has no primary domain, all of its domains are used. Unlike the asset owner rule, the business role is not checked.
- The *belongs to domain* relationship records a link for the relationship graph and the lineage views. Changing it does not change the domain assignment, filters, tags or approvals.
- The ontology has no *has domain* relationship.
- The Logical Entity type has an *entity domain* text field. It is free text, and nothing in the platform reads it.

## Concepts

- **Linked business concepts** are the links that count. They appear on domain, contract and asset pages. The platform stores them with the entity and in the knowledge graph. The Unity Catalog tag sync sends them as tags for active table, view and metric view assets, for data contract schemas, and for concepts linked directly to Unity Catalog catalogs, schemas, tables and columns.
- The *has semantic concept* relationship expresses the same idea in the relationship graph. Creating it adds a link for the relationship and lineage views only. It does not add a linked business concept, so it does not appear in the linked concepts list or the knowledge graph.
- Concept owners are business owners. Assign them in the **Ownership** panel on the concept page. The knowledge API also keeps owner records on concepts, but the web app does not use them.

## Migration notes

- The single domain fields that earlier versions stored on teams, products, contracts and assets no longer exist. Domains are assignments. If an entity shows no domain, assign one with the domain selector.
- Values in the Owner field are not converted into business owners. To have them count for notifications, approvals and filters, assign them as business owners in the Ownership panel.
- Relationships you created (*has owner*, *belongs to domain*, *has semantic concept*) are not converted into business owners, domain assignments or linked business concepts. Enter the same information in the matching place. The relationships don't affect governance. Keep them only if you want them in the relationship graph and lineage views.
- If an entity's Owner field, primary domain or linked concepts disagree with its business owners or assignments, the place listed under **Use this** is the one the platform acts on.

## See also

- [Core Concepts](../introduction/concepts): definitions of domains, teams, assets and semantic models.
- [Basic Elements](./basic_elements#work-with-domains): creating and editing domains.
