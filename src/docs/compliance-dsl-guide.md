# Compliance DSL - Quick Guide

## Overview

The Compliance DSL enables you to write declarative rules for checking compliance across your Databricks Unity Catalog objects and application entities. Rules are evaluated automatically and can trigger actions like tagging, notifications, or custom error messages.

## Syntax

```
MATCH (entity:Type)
WHERE filter_condition
ASSERT compliance_condition
ON_PASS action
ON_FAIL action
```

### Key Components

- **MATCH**: Specifies which entity types to check (e.g., tables, data products)
- **WHERE**: Optional filter to narrow down entities before checking
- **ASSERT**: The actual compliance condition to verify
- **ON_PASS/ON_FAIL**: Actions to execute based on the result

## Supported Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `=` | Equality | `obj.status = 'active'` |
| `!=` | Not equal | `obj.owner != 'unknown'` |
| `>`, `<`, `>=`, `<=` | Comparison | `obj.score >= 95` |
| `MATCHES` | Regex match | `obj.name MATCHES '^[a-z_]+$'` |
| `IN` | List membership | `obj.type IN ['table', 'view']` |
| `CONTAINS` | Substring check | `obj.description CONTAINS 'PII'` |
| `AND`, `OR`, `NOT` | Boolean logic | `obj.active AND NOT obj.deprecated` |

## Built-in Functions

| Function | Description | Example |
|----------|-------------|---------|
| `HAS_TAG(key)` | Check if tag exists | `HAS_TAG('data-product')` |
| `COLUMNS_WITHOUT_TAG_COUNT(key)` | Columns of a UC table without the tag | `COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0` |
| `TAGGED_COLUMN_COUNT(key)` | Columns of a UC table with the tag | `TAGGED_COLUMN_COUNT('pii') > 0` |
| `TAG(key)` | Get tag value | `TAG('domain') = 'finance'` |
| `LENGTH(str)` | String length | `LENGTH(obj.name) <= 64` |
| `UPPER(str)` | Convert to uppercase | `UPPER(obj.name)` |
| `LOWER(str)` | Convert to lowercase | `LOWER(obj.name) = obj.name` |
| `HAS_CONCEPT(iri_or_label)` | Check a linked semantic concept (products, contracts, domains) | `HAS_CONCEPT('Customer')` |

On data products, data contracts and domains, a tag key is the tag's
`namespace/name` or its name; the name alone only works while no other namespace
has a tag of that name on the entity (see the
[DSL reference](compliance-dsl-reference.md#tag-functions)).

## Available Actions

| Action | Syntax | Description |
|--------|--------|-------------|
| `PASS` | `PASS` | Mark as successful (default) |
| `FAIL` | `FAIL 'message'` | Mark as failed with custom message |
| `ASSIGN_TAG` | `ASSIGN_TAG key: 'value'`, `ASSIGN_TAG 'namespace/name': 'value'`, `ASSIGN_TAG 'namespace/name'` | Add or update a tag on the entity. Quote the key for a tag outside the default namespace. Without a value only the tag is assigned and an existing value is kept; `''` clears the value |
| `REMOVE_TAG` | `REMOVE_TAG key`, `REMOVE_TAG 'namespace/name'` | Remove a tag from the entity |
| `NOTIFY` | `NOTIFY 'email@example.com'` or `NOTIFY recipient:'Data Stewards'` | Send an in-app notification. Each recipient gets one notification per run that summarizes the entities. Non-admins may notify themselves (`self`), the entity's owners and the Notification Recipients their roles allow |

## Practical Examples

### Example 1: Naming Convention Enforcement

**Scenario**: Ensure all tables and views follow lowercase snake_case naming, while views must start with `v_`.

```
MATCH (obj:Object)
WHERE obj.type IN ['table', 'view']
ASSERT
  CASE obj.type
    WHEN 'view' THEN obj.name MATCHES '^v_[a-z][a-z0-9_]*$'
    WHEN 'table' THEN obj.name MATCHES '^[a-z][a-z0-9_]*$'
  END
ON_FAIL FAIL 'Names must be lowercase_snake_case. Views must start with "v_"'
ON_FAIL ASSIGN_TAG compliance_issue: 'naming_violation'
```

**Examples**:
- ✅ `customer_orders` (table)
- ✅ `v_active_customers` (view)
- ❌ `CustomerOrders` (table - uppercase)
- ❌ `orders_view` (view - missing `v_` prefix)

---

### Example 2: PII Data Protection

**Scenario**: All tables containing PII must be encrypted with AES256 and notify security team if violations are found.

```
MATCH (tbl:table)
WHERE HAS_TAG('contains_pii') AND TAG('contains_pii') = 'true'
ASSERT TAG('encryption') = 'AES256'
ON_FAIL FAIL 'PII data must be encrypted with AES256'
ON_FAIL ASSIGN_TAG security_risk: 'high'
ON_FAIL NOTIFY 'security-team@company.com'
ON_PASS ASSIGN_TAG last_compliance_check: '2025-01-15'
```

**What it checks**:
- If a table is tagged with `contains_pii: true`
- Then it must have `encryption: AES256` tag
- On failure: assigns risk tag and alerts security team
- On success: updates last check timestamp

---

### Example 3: Data Product Ownership

**Scenario**: All active data products must have a valid owner assigned.

```
MATCH (prod:data_product)
WHERE prod.status IN ['active', 'published']
ASSERT prod.owner != 'unknown' AND LENGTH(prod.owner) > 0
ON_FAIL FAIL 'Active data products must have a valid owner assigned'
ON_FAIL ASSIGN_TAG needs_attention: 'missing_owner'
ON_FAIL NOTIFY 'data-governance@company.com'
ON_PASS REMOVE_TAG needs_attention
```

**What it checks**:
- Only active or published data products
- Owner field must not be 'unknown' or empty
- Failures are tagged and governance team is notified
- Successful checks remove the attention tag

---

### Example 4: Data Contract Quality Standards

**Scenario**: All active data contracts must maintain a quality score above 95%.

```
MATCH (contract:data_contract)
WHERE contract.status = 'active'
ASSERT
  HAS_TAG('quality_score') AND
  TAG('quality_score') >= '95'
ON_FAIL FAIL 'Data quality score must be at least 95% for active contracts'
ON_FAIL ASSIGN_TAG quality_status: 'below_threshold'
ON_FAIL NOTIFY 'data-quality-team@company.com'
ON_PASS ASSIGN_TAG quality_status: 'meets_standard'
```

**What it checks**:
- Active contracts only
- Must have a quality_score tag
- Score must be 95 or higher
- Tags updated to reflect current quality status

---

### Example 5: Table and View Tagging Requirements

**Scenario**: All production tables and views must be tagged with a data product or explicitly marked as excluded.

```
MATCH (obj:Object)
WHERE obj.type IN ['table', 'view'] AND obj.catalog = 'production'
ASSERT HAS_TAG('data-product') OR HAS_TAG('excluded-from-products')
ON_FAIL FAIL 'All production tables/views must be tagged with a data product or marked as excluded'
ON_FAIL ASSIGN_TAG compliance_status: 'untagged'
ON_FAIL ASSIGN_TAG last_violation_date: '2025-01-15'
ON_PASS REMOVE_TAG compliance_status
```

**What it checks**:
- Only objects in the 'production' catalog
- Must have either `data-product` tag OR `excluded-from-products` tag
- Multiple tags applied on failure for tracking
- Clears compliance status tag when passing

---

### Example 6: Schema Documentation Requirements

**Scenario**: All schemas must have a meaningful comment/description of at least 20 characters.

```
MATCH (sch:schema)
WHERE sch.catalog != 'temp'
ASSERT
  sch.comment != '' AND
  LENGTH(sch.comment) >= 20
ON_FAIL FAIL 'Schemas must have a description of at least 20 characters'
ON_FAIL ASSIGN_TAG documentation_status: 'incomplete'
ON_FAIL NOTIFY 'data-documentation-team@company.com'
ON_PASS ASSIGN_TAG documentation_status: 'complete'
```

**What it checks**:
- All schemas except in 'temp' catalog
- Comment field must exist and be at least 20 characters
- Documentation team is notified of violations
- Tags reflect current documentation status

---

### Example 7: Column Documentation on Tables

**Scenario**: At least 80% of the columns of every production table have a comment, and all
partition columns do.

```
MATCH (t:table)
WHERE t.catalog = 'production'
ASSERT
  t.column_comment_ratio >= 0.8 AND
  t.partition_columns_without_comment_count = 0
ON_FAIL FAIL 'Comment at least 80% of the columns and every partition column'
```

**What it checks**:
- `column_comment_ratio` is the share of columns with a comment (blank comments count as
  missing); it is null for a table with no columns, so such a table fails
- `partition_columns_without_comment_count` counts partition columns without a comment
- `primary_key_columns_without_comment_count` and `foreign_key_columns_without_comment_count`
  count the key columns of the table's constraints that have no comment; they are read with one
  `tables.get` per table the rule selects, and a table whose constraints can't be read is
  reported as not evaluated, not passed (scope such a rule with `WHERE t.catalog = ...`)
- See the DSL reference for every column field

---

### Example 8: Classified Tables With Known Sources

**Scenario**: Every production table carries a classification tag and has at least one
upstream table in lineage.

```
MATCH (t:table)
WHERE t.catalog = 'production'
ASSERT
  HAS_TAG('data_classification') AND
  t.upstream_count > 0
ON_FAIL FAIL 'Tag the table with data_classification and make sure its sources are in lineage'
```

**What it checks**:
- `HAS_TAG` reads the table's governed tags from `system.information_schema.table_tags`
- `upstream_count` counts the distinct tables the table was written from in the last 90 days
  (`system.access.table_lineage`). A table last written longer ago reads `0` and fails this
  check: leave tables loaded less than quarterly out in the `WHERE`
- Both are read through the app's SQL warehouse, in a few statements per catalog and only
  for the schemas the `WHERE` selects. Without a warehouse or access to these system tables, the tables are
  reported as *not evaluated* and the run shows a warning, instead of failing them as untagged

---

### Example 9: Every Column Classified

**Scenario**: Every column of the CRM tables carries a `data_classification` tag.

```
MATCH (t:table)
WHERE t.catalog = 'production' AND t.schema = 'crm'
ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0
ON_FAIL FAIL 'Tag every column with data_classification'
```

**What it checks**:
- `COLUMNS_WITHOUT_TAG_COUNT` counts the table's columns without the tag, read from
  `system.information_schema.column_tags` in one statement per catalog through the app's SQL
  warehouse; `TAGGED_COLUMN_COUNT` counts those with it
- Without a warehouse or access to the system table, the tables are reported as *not
  evaluated*, not failed or passed
- In an asset's maturity gates the functions read the column tags too, when
  `MATURITY_UC_DATA_ENABLED` is on (see the User Guide, *Maturity Levels for Tables and Views*);
  with the setting off a gate that depends on them is not met

---

### Example 10: Maturity Gates for Table and View Assets

**Scenario**: A maturity level for table assets requires a real description and documented
columns. Like the default gates, it is a bare `ASSERT`: the maturity evaluator runs it
against one asset at a time, as `obj`.

```
ASSERT LENGTH(obj.description) >= 50 AND obj.column_comment_ratio >= 0.5
```

**What it checks**:
- The asset's own fields: `has_owner`, `owner_count`, `has_domain`, `description`,
  `has_description`, `business_term_count`, `tag_count`, `HAS_TAG('x')`,
  `effective_certification`, `is_certification_expired`, `quality_check_count`, and one
  `prop_<key>` per custom property
- With `MATURITY_UC_DATA_ENABLED` on, the governed tags (`HAS_TAG`, `TAG`), the column tags
  (`COLUMNS_WITHOUT_TAG_COUNT`, `TAGGED_COLUMN_COUNT`) and the lineage counts
  (`upstream_count`, `downstream_count`) of the table, as in Examples 8 and 9
- The column fields of the Unity Catalog table it points to (`column_count`,
  `columns_without_comment_count`, `column_comment_ratio`, the partition fields); they
  are missing when the table can't be read, so the gate fails
- **Load default asset levels** (Settings → Maturity Levels) adds a ladder built from these
  fields; the *Unity Catalog Tag Sync* job can publish the level reached as a table tag
  (`{ASSET.MATURITY}`, `{ASSET.MATURITY_ORDER}`). See the User Guide, *Maturity Levels for
  Tables and Views*

---

### Example 11: Concept Coverage for Data Products

**Scenario**: Active data products must be linked to at least one business concept.

```
MATCH (prod:data_product)
WHERE prod.status = 'active'
ASSERT HAS_CONCEPT('Customer') OR prod.concept_count > 0
ON_FAIL FAIL 'Active data products must be linked to a business concept'
ON_FAIL ASSIGN_TAG needs_attention: 'missing_concept'
```

Link a concept to the product; the next run reads the link. To require one
specific concept, compare its IRI (`HAS_CONCEPT('https://example.com/ontology#Customer')`) or its
label. To check the domain and owner together:

```
MATCH (contract:data_contract)
ASSERT contract.has_owner = True AND LENGTH(contract.domain_name) > 0
ON_FAIL FAIL 'Contracts need an owning team and a domain'
```

---

## Entity Types

You can write rules for these entity types:

### Unity Catalog Objects
- `catalog` - Unity Catalog catalogs
- `schema` - Database schemas
- `table` - Data tables
- `view` - Views, including materialized views and metric views
- `function` - SQL/Python functions
- `volume` - Volumes for file storage

### Application Entities
- `data_product` - Data products
- `data_contract` - Data contracts
- `domain` - Business domains
- `glossary_term` - Business glossary terms
- `review` - Asset review requests

### Generic
- `Object` - Matches all entity types

Type names ignore case and underscores, so `MATCH (p:DataProduct)` is the same
as `MATCH (p:data_product)`, in compliance runs and in workflow policy checks.
When a rule matches no entity, its run succeeds with a "no entities matched"
warning and no results.

## Common Properties

Different entities expose different properties. Here are the most common:

| Property | Description | Example |
|----------|-------------|---------|
| `type` | Entity type | `obj.type = 'table'` |
| `name` | Entity name | `obj.name MATCHES '^v_'` |
| `owner` | Owning team id (data products, contracts, domains) | `obj.has_owner = True` |
| `owner_emails` | Emails of the owning team's users | `LENGTH(obj.owner_emails) > 0` |
| `concept_count` | Number of linked concepts | `obj.concept_count > 0` |
| `status` | Status field | `obj.status = 'active'` |
| `catalog` | Parent catalog | `obj.catalog = 'prod'` |
| `schema` | Parent schema | `obj.schema = 'finance'` |
| `comment` | Description | `LENGTH(obj.comment) > 10` |
| `tags` | Tag dictionary | `HAS_TAG('domain')` |
| `created_at` | Creation time | Available for filtering |
| `updated_at` | Update time | Available for filtering |

## Tips and Best Practices

1. **Start Simple**: Test rules on a small subset using the `limit` parameter before running on all entities

2. **Use WHERE Efficiently**: Filter entities in the WHERE clause to improve performance:
   ```
   WHERE obj.catalog = 'production'  # Better than checking in ASSERT
   ```

3. **Provide Clear Messages**: Users need actionable feedback:
   ```
   ON_FAIL FAIL 'Tables must follow naming convention: lowercase_with_underscores'
   ```

4. **Tag for Tracking**: Use tags to track compliance over time:
   ```
   ON_FAIL ASSIGN_TAG last_failed: '2025-01-15'
   ON_PASS REMOVE_TAG last_failed
   ```

5. **Notify Appropriately**: Don't spam - notify only on critical violations:
   ```
   WHERE obj.catalog = 'production' AND HAS_TAG('critical')
   ON_FAIL NOTIFY 'urgent-alerts@company.com'
   ```

6. **Test Regex Patterns**: Verify your regex patterns work as expected:
   ```python
   import re
   pattern = r'^[a-z][a-z0-9_]*$'
   re.match(pattern, 'valid_name')  # Test first!
   ```

## Running Rules

Rules are executed via the ComplianceManager:

```python
from src.controller.compliance_manager import ComplianceManager

# Create or load a policy with your DSL rule
policy = compliance_manager.get_policy(db, policy_id)

# Run the policy (optionally with a limit for testing)
run = compliance_manager.run_policy_inline(db, policy=policy, limit=100)

# Check results
print(f"Success: {run.success_count}, Failures: {run.failure_count}")
print(f"Compliance Score: {run.score}%")
```

## Error Messages

The DSL provides helpful error messages when rules are malformed:

```
Lexer error at line 2, column 15: Unterminated string
Parser error at line 3, column 8: Expected ')', got 'AND'
Evaluation error: Unknown function: INVALID_FUNC
DSL evaluation error: IN operator requires list on right side
```

## Need Help?

- Check the [Compliance DSL Reference](/user-docs/compliance-dsl-reference) for complete syntax documentation
- Review existing policies in: `src/backend/src/data/compliance.yaml`
- Run tests: `pytest src/backend/tests/test_compliance_dsl.py -v`
- Access documentation via Settings → Documentation in the application
