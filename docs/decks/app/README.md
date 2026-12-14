# Ontos decks app

One Databricks App serves every deck: a picker at `/`, each deck in its own folder
(`/pitch/`, `/ontologies/`, `/access-policies/`, `/arf/`), and an "← All decks" button in each deck. `build.sh` skips decks
that aren't checked in (today only `arf/` is). `/deck.html` redirects to the pitch deck for old links.

```bash
./build.sh /tmp/ontos-decks-app
databricks workspace import-dir /tmp/ontos-decks-app /Workspace/Users/<you>/apps/<app-name> --overwrite --profile <profile>
databricks apps deploy <app-name> --source-code-path /Workspace/Users/<you>/apps/<app-name> --profile <profile>
```

To add a deck: add a `name:folder` pair in `build.sh` and a card in `index.html`; give the deck an `<a class="notes-link home-link" href="../">` button.
