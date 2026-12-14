---
sidebar_position: 2
---

# Databricks Labs setup

The following section will walk you through the basic installation and configuration of Ontos in a Databricks workspace. 

## Configuration process

### Step 1: Clone Ontos repository {#dbsetup_step1}
   1. From the official Databricks Labs [page](https://github.com/databrickslabs/ontos.git), clone the ontos repository. In GitHub, select *Clone* and copy the HTTPS URL. 
   2. Select *Workspace* from the left-hand side menu in Databricks
   3. In your preferred directory, click on the *Create* button in the top-right corner and select *Git Folder*
   4. Paste the HTTPS URL from GitHub and provide a git folder name (optional). You should see the folder created and all files cloned into your Databricks workspace, a shown below. 

![Clone repo](../assets/clone_repo.gif)

### Step 2: Setup Lakebase Database {#dbsetup_step2}
:::info[**Reusing Lakebase Instance**]
If you prefer to reuse an existing instance and schema/database, you can **skip** this step and proceed to [Step 3](#dbsetup_step3).
:::
To configure a new Lakebase instance that Ontos will use, refer to the process described in [Lakebase Instance](../dev_guide/lakebase_setup.md) before moving on with this tutorial.


### Step 3: Create App {#dbsetup_step3}

   1. Select *Compute* from the left-hand side menu in Databricks
   2. Go to the Apps tab and click on *Create App*
   3. From the app creation page, select *Create a custom app*
   4. Give the app a name and a description (optional). Then select *Next: Configure*
   5. On the App Resources page, click *Add Resource*. To get started, you’ll need to add the following basic resources:

| Reource | Description | Key |
| -------- | -------- | -------- |
| SQL Warehouse    | DBSQL instance resource from the workspace. The value is mapped to the environment variable *DATABRICKS_WAREHOUSE_ID* | sql-warehouse   |
| Database    | Lakebase PostgreSQL instance resource. The value is mapped to the environment variable *POSTGRES_HOST*   | database   |
| Unity Gateway model service    | Model service for the AI features, *Can execute* (e.g. `system.ai.claude-sonnet-4-5`). The value is mapped to the environment variable *LLM_ENDPOINT*   | model-service  |

:::warning

Make sure the parameter **PGSCHEMA** on the `app.yml` file corresponds to your Lakebase database/schema name.

:::

   6. Under *User authorization*, add the scopes listed in `src/manifest.yaml` (including `ai-gateway`, used to call the model service as the signed-in user, e.g. for ontology generation). See [AI Features (Unity Gateway)](https://github.com/databrickslabs/ontos/blob/development/CONFIGURING.md#ai-features-unity-gateway) for grants and for migrating an app that uses a serving endpoint.
   7. Click on _Create App_ and review deployment in the app main page

![Create app](../assets/create_app.gif)

:::info[**Environment Variables Reference**]
For a full reference and purpose of each environment configuration variable, refer to the [Environment Variables](../dev_guide/env_var) section.
:::

### Step 4: Ontos Application Deployment {#dbsetup_step4}

   1. On the main application page of your newly created app, go to the Authorization tab and copy the UUID of the pre-created Service Principal. The name follows the syntax `app-id <app name>`. 
   2. On the SQL query used on Step 2, run the following statement: 

   ```sql
   GRANT CREATE ON DATABASE “<your_app_database>” TO  "<UUID of SP>";
   ```

   3. Back to your main app Overview page, click on *Deploy* locate in the top-right corner. 
   4. Select the `ontos/src` directory of the Git Folder you created in Step 1. 
   5. Once the Deployment is complete, your application will be Available and Running on the URL shown in the Overview app page. 

![Configure app](../assets/app_config.gif)

### Advanced: shipping a prebuilt frontend {#dbsetup_prebuilt}

By default the Databricks Apps builder runs the frontend build (`npm ci` + `vite build`) via `src/scripts/build_static.sh`. In constrained environments that build can exceed the Apps build-time deadline. You can instead build the frontend locally and ship the bundle:

1. Build the frontend locally so that `src/backend/static` contains the compiled assets (including `index.html`) — e.g. run `src/scripts/build_static.sh` on your machine.
2. Make the skip an **explicit** choice, so a normal deploy still rebuilds:
   - set `SKIP_FRONTEND_BUILD=1` in `app.yaml`, **or**
   - write an empty marker file at `src/backend/static/.prebuilt`.
3. Upload `src/backend/static` into the app's source folder in the workspace.

:::warning
`src/backend/static` is in `.gitignore`, and both `databricks sync` and bundle deploys skip gitignored files — so the prebuilt bundle will **not** reach the builder through the normal Git-folder or bundle flow. You must copy `src/backend/static` into the deployed source folder yourself (for example via the workspace file browser). If the skip is requested but `index.html` is missing, the build fails rather than starting an app with no UI.
:::

## Next Steps

Congratulations! 🎉 

You have successfully completed the basic setup of Ontos on Databricks. 🚀








