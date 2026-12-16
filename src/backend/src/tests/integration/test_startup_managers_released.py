"""Starting the managers again lets the previous ones go.

When startup kept a manager in a module-level list, every start's whole manager
graph (search index, ontology graphs, ...) stayed in memory until the process
ended. The integration ``client`` fixture then started them for every test, and
the CI runner ran out of memory.
"""
import gc
import weakref

from src.app import app
from src.common.search_registry import SEARCHABLE_ASSET_MANAGERS
from src.utils import startup_tasks


def test_the_search_registry_holds_classes_only(client):
    assert all(isinstance(entry, type) for entry in SEARCHABLE_ASSET_MANAGERS)


def test_starting_the_managers_again_frees_the_previous_ones(client):
    # The fixture keeps the managers it hands out for the next test: start a set of our own
    startup_tasks.initialize_managers(app)  # the client fixture puts app.state back afterwards
    previous = weakref.ref(app.state.tags_manager)

    startup_tasks.initialize_managers(app)
    gc.collect()

    assert previous() is None
