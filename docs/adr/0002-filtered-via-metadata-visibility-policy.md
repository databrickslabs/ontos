# `Filtered` is a built-in Metadata Visibility Access Policy, not a hard-coded domain check

The `Filtered` app-role level ("see only entities of my domains") was declared early but never enforced. We implement it as a built-in ODRL Access Policy whose Policy Target is **Metadata Visibility**. The policy compares the entity's Domain with the user's Domain Affiliations, and Ontos evaluates it in-app for data products, data contracts, assets, search and Ask Ontos. Ontos then has a single rule language for "who may see or use what". Admins can refine visibility (e.g. "Finance also sees Shared-Reference products") by editing a policy instead of waiting for code. Partial output-port access later uses the same party-vs-asset comparison.

## Considered Options

- **Hard-coded `entity.domain ∈ user.affiliations` check in each manager**: rejected. It's simpler, but every refinement becomes a code change, and the visibility rules would live outside the policy model admins already use.
- **Hard boundary derived from HR data alone**: rejected. Visibility then depends on directory data quality, e.g. a stale department hides products. Affiliations combine directory, group, team and approved self-declared sources, and domain-less entities stay visible to everyone.

## Consequences

- Every Access Policy carries a Policy Target (Data Access or Metadata Visibility). The UC grant compiler must skip Metadata Visibility policies, or the built-in policy would turn into data grants.
- The ODRL engine needs constraints that compare a party attribute with an asset attribute (a right-operand reference), not only literals.
- Authority Relation rules are ODRL-shaped too, but they encode business decisions and are not Access Policies. They stay out of the Access Policies list.
