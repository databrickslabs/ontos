"""Saved administrator templates bind real HTTP preview and confirmation plans."""

import json

from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.tests.integration.test_knowledge_publications_acceptance import (
    BASE,
    context,  # noqa: F401 - shared real-source fixture
    create,
)


def test_template_body_omission_roundtrip_and_admin_change_invalidates_confirmation(context):  # noqa: F811
    ctx = context
    settings = (
        ctx.db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one()
    )
    values = json.loads(settings.configuration)
    values["knowledge_templates"] = {
        "governance": {
            "body_sections": [{"title": "Purpose", "rule": {"value": "Reviewed recipe"}}]
        }
    }
    settings.configuration = json.dumps(values)
    ctx.db.commit()
    initial = create(ctx)
    config = initial["config"]
    assert "body_sections" not in config
    config["template_id"] = "governance"
    response = ctx.client.put(BASE + "/publications/" + initial["id"], json=config)
    assert response.status_code == 200, response.text
    record = response.json()
    assert "body_sections" not in record["config"]
    assert "Reviewed recipe" in record["plan"]["page"]["body"]
    assert record["plan"]["provenance"]["body_sections.0"]["configuration_layer"] == "template"
    confirm = {
        "plan_hash": record["plan"]["plan_hash"],
        "acknowledge_audience": True,
        "reviewed_llm": True,
    }
    response = ctx.client.post(BASE + "/publications/" + record["id"] + "/confirm", json=confirm)
    assert response.status_code == 200, response.text
    values["knowledge_templates"]["governance"]["body_sections"][0]["rule"]["value"] = (
        "Changed recipe"
    )
    settings.configuration = json.dumps(values)
    ctx.db.commit()
    response = ctx.client.post(BASE + "/publications/" + record["id"] + "/confirm", json=confirm)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "publication_stale"
    ctx.jobs.run_job.assert_not_called()


def test_required_title_preserve_needs_authorized_existing_publication(context):  # noqa: F811
    from src.db_models.knowledge_publications import KnowledgePublicationDb

    ctx = context
    initial = create(ctx)
    config = initial["config"]
    config["fields"]["display_name"] = {"mode": "preserve"}
    response = ctx.client.post(BASE + "/preview", json=config)
    assert response.status_code == 200, response.text
    assert any(
        issue["blocking"] and issue["field"] == "display_name"
        for issue in response.json()["issues"]
    )
    row = ctx.db.get(KnowledgePublicationDb, initial["id"])
    row.remote_name = "pages/539120a1-7e13-4c9f-87e7-9db3981e472e"
    ctx.db.commit()
    response = ctx.client.post(BASE + "/preview", params={"publication_id": row.id}, json=config)
    assert response.status_code == 200, response.text
    assert not any(
        issue["blocking"] and issue["field"] == "display_name"
        for issue in response.json()["issues"]
    )
