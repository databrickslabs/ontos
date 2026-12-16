"""PATCH/PUT bodies for Access Policy entities: an explicit null name is a 422, not a NOT NULL 500."""
import pytest
from pydantic import ValidationError

from src.models.access_policies import AccessPolicyUpdate, CollectionUpdate


@pytest.mark.parametrize("model", [AccessPolicyUpdate, CollectionUpdate])
def test_explicit_null_name_is_rejected(model):
    with pytest.raises(ValidationError) as e:
        model.model_validate({"name": None})
    assert "name can't be null" in str(e.value)


@pytest.mark.parametrize("model", [AccessPolicyUpdate, CollectionUpdate])
def test_a_missing_name_is_still_fine(model):
    assert model.model_validate({"description": "clarified"}).name is None
