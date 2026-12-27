import json
from types import SimpleNamespace
from typing import Dict, Iterable, List, Optional
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from src.repositories.teams_repository import team_repo, team_member_repo
from src.repositories.data_domain_repository import data_domain_repo
from src.repositories.entity_domain_association_repository import entity_domain_repo
from src.controller.tags_manager import TagsManager
from src.models.teams import (
    TeamCreate,
    TeamUpdate,
    TeamRead,
    TeamSummary,
    TeamMemberCreate,
    TeamMemberUpdate,
    TeamMemberRead
)
from src.models.tags import AssignedTag, AssignedTagCreate
from src.db_models.teams import TeamDb, TeamMemberDb
from src.common.errors import ConflictError, NotFoundError
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
from src.common.team_role_override import team_role_overrides
from src.db_models.settings import AppRoleDb
from src.common.database import get_session_factory

from src.common.logging import get_logger
logger = get_logger(__name__)


class InvalidMemberSetError(ValueError):
    """A submitted team member set has blank or duplicate identifiers."""


class TeamsManager(SearchableAsset):
    def __init__(self, tags_manager: Optional[TagsManager] = None):
        self.team_repo = team_repo
        self.team_member_repo = team_member_repo
        self.domain_repo = data_domain_repo
        self.tags_manager = tags_manager or TagsManager()
        logger.debug("TeamsManager initialized.")

    # --- SearchableAsset Implementation ---
    def _build_search_index_item(self, team: TeamDb) -> Optional[SearchIndexItem]:
        """Build a SearchIndexItem from a Team DB model."""
        if not getattr(team, 'id', None) or not getattr(team, 'name', None):
            return None
        return SearchIndexItem(
            id=f"team::{team.id}",
            type="team",
            feature_id="teams",
            # Display title first, like projects. A field named "title" always resolves
            # to item.title in both search backends, so keeping the display title in
            # extra_data["title"] left it unsearchable; the slug-ish name goes there instead.
            title=getattr(team, 'title', None) or team.name,
            description=getattr(team, 'description', '') or "",
            link=f"/teams/{team.id}",
            tags=[],
            extra_data={"name": team.name},
        )

    def _update_search_index(self, team: TeamDb) -> None:
        """Build + upsert the search-index item for a team (keeps global search fresh on
        every create/update, not just at startup; #919 review)."""
        try:
            item = self._build_search_index_item(team)
            if item:
                self._notify_index_upsert(item)
        except Exception as e:
            logger.debug(f"Failed to upsert team {getattr(team, 'id', '?')} in search index: {e}")

    def get_search_index_items(self) -> List[SearchIndexItem]:
        """Fetch teams and map them to SearchIndexItem format for global search."""
        logger.info("Fetching teams for search indexing...")
        items: List[SearchIndexItem] = []
        try:
            session_factory = get_session_factory()
            if not session_factory:
                logger.warning("Session factory not available; cannot index teams.")
                return []
            with session_factory() as db:
                for team in self.team_repo.get_multi_with_members(db, limit=10000):
                    item = self._build_search_index_item(team)
                    if item:
                        items.append(item)
            logger.info(f"Prepared {len(items)} teams for search index.")
            return items
        except Exception as e:
            logger.error(f"Error fetching or mapping teams for search: {e}", exc_info=True)
            return []

    def _serialize_list_fields(self, data: dict) -> dict:
        """Helper to serialize list fields to JSON strings for database storage."""
        # Tags are now handled through TagsManager, remove from data
        if 'tags' in data:
            del data['tags']
        # Domain assignment is handled through the junction table, not a column.
        data.pop('domain_ids', None)
        data.pop('primary_domain_id', None)
        if 'metadata' in data and isinstance(data['metadata'], dict):
            data['extra_metadata'] = json.dumps(data.pop('metadata'))
        elif 'metadata' in data:
            data.pop('metadata')
        return data

    def _apply_domains(self, team_read: TeamRead, assigned_domains) -> TeamRead:
        """Populate the read model's domain fields from a list of AssignedDomain."""
        team_read.domains = assigned_domains or []
        team_read.domain_ids = [d.domain_id for d in team_read.domains]
        primary = next((d.domain_id for d in team_read.domains if d.is_primary), None)
        team_read.primary_domain_id = primary
        return team_read

    def _convert_db_to_read_model(
        self, db_team: TeamDb, db: Optional[Session] = None, assigned_domains=None
    ) -> TeamRead:
        """Helper to convert DB model to Read model."""
        team_read = TeamRead.model_validate(db_team)

        # Populate domain assignments (from batch map if provided, else fetch).
        if assigned_domains is None and db:
            try:
                assigned_domains = entity_domain_repo.get_domains_for_entity(
                    db, entity_type="team", entity_id=db_team.id
                )
            except Exception as e:
                logger.warning(f"Failed to load domains for team {db_team.id}: {e}")
                assigned_domains = []
        self._apply_domains(team_read, assigned_domains or [])

        # Load tags from TagsManager
        if db:
            try:
                assigned_tags = self.tags_manager.list_assigned_tags(
                    db, entity_id=db_team.id, entity_type="team"
                )
                team_read.tags = assigned_tags
            except Exception as e:
                logger.warning(f"Failed to load tags for team {db_team.id}: {e}")
                team_read.tags = []

        return team_read

    def _convert_many_to_read_models(self, db: Session, db_teams: List[TeamDb]) -> List[TeamRead]:
        """Convert many teams to read models, batch-loading domain assignments (no N+1)."""
        if not db_teams:
            return []
        domains_map = entity_domain_repo.get_domains_for_entities(
            db, entity_type="team", entity_ids=[t.id for t in db_teams]
        )
        return [
            self._convert_db_to_read_model(t, db, assigned_domains=domains_map.get(t.id, []))
            for t in db_teams
        ]

    def _convert_db_to_summary_model(self, db_team: TeamDb, assigned_domains=None) -> TeamSummary:
        """Helper to convert DB model to Summary model."""
        assigned_domains = assigned_domains or []
        return TeamSummary(
            id=db_team.id,
            name=db_team.name,
            title=db_team.title,
            domain_ids=[d.domain_id for d in assigned_domains],
            primary_domain_id=next((d.domain_id for d in assigned_domains if d.is_primary), None),
            member_count=len(db_team.members) if db_team.members else 0
        )

    def _resolve_domain_name_to_id(self, db: Session, domain_name: str) -> Optional[str]:
        """Helper to resolve domain name to domain ID."""
        if not domain_name:
            return None
        try:
            # Get all domains and find by name
            domains = self.domain_repo.get_multi(db)
            for domain in domains:
                if domain.name == domain_name:
                    return domain.id
            logger.warning(f"Domain '{domain_name}' not found")
            return None
        except Exception as e:
            logger.error(f"Error resolving domain name '{domain_name}': {e}")
            return None

    @staticmethod
    def _normalize_primary_domain(domain_ids: List[str], primary_domain_id: Optional[str]) -> Optional[str]:
        """Clamp the primary to the assigned set: keep it when present, else fall back to
        the first id (or None when unassigned). Mirrors the contract/product resolvers so a
        primary_domain_id outside domain_ids can't reach set_domains_for_entity and turn its
        ValueError into an HTTP 500."""
        if not domain_ids:
            return None
        if primary_domain_id and primary_domain_id in domain_ids:
            return primary_domain_id
        return domain_ids[0]

    # Team CRUD operations
    def create_team(self, db: Session, team_in: TeamCreate, current_user_id: str) -> TeamRead:
        """Creates a new team."""
        logger.debug(f"Attempting to create team: {team_in.name}")

        # Check if team name already exists
        existing_team = self.team_repo.get_by_name(db, name=team_in.name)
        if existing_team:
            raise ConflictError(f"Team with name '{team_in.name}' already exists.")

        # Prepare data for database
        db_obj_data = team_in.model_dump(exclude_unset=True)
        db_obj_data['created_by'] = current_user_id
        db_obj_data['updated_by'] = current_user_id

        # Extract tags + domains before serialization
        tags_data = db_obj_data.get('tags', [])
        domain_ids = team_in.domain_ids or []
        primary_domain_id = self._normalize_primary_domain(domain_ids, team_in.primary_domain_id)
        self._serialize_list_fields(db_obj_data)

        db_team = TeamDb(**db_obj_data)

        try:
            db.add(db_team)
            db.flush()
            db.refresh(db_team)

            # Assign domains via the junction table
            if domain_ids:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="team", entity_id=db_team.id,
                    domain_ids=domain_ids, primary_domain_id=primary_domain_id,
                    assigned_by=current_user_id,
                )

            # Handle tags if provided
            if tags_data:
                # Convert string tags to AssignedTagCreate objects
                tag_creates = []
                for tag in tags_data:
                    if isinstance(tag, str):
                        tag_creates.append(AssignedTagCreate(tag_fqn=tag))
                    elif isinstance(tag, dict):
                        tag_creates.append(AssignedTagCreate(**tag))

                if tag_creates:
                    self.tags_manager.set_tags_for_entity(
                        db, entity_id=db_team.id, entity_type="team",
                        tags=tag_creates, user_email=current_user_id
                    )

            logger.info(f"Successfully created team '{db_team.name}' with id: {db_team.id}")
            # Index the new team so global search finds it before the next full rebuild (#919 review).
            self._update_search_index(db_team)
            return self._convert_db_to_read_model(db_team, db)
        except IntegrityError as e:
            db.rollback()
            logger.warning(f"Integrity error creating team '{team_in.name}': {e}")
            if "unique constraint" in str(e).lower():
                raise ConflictError(f"Team with name '{team_in.name}' already exists.")
            raise
        except Exception as e:
            db.rollback()
            logger.exception(f"Error creating team '{team_in.name}': {e}")
            raise

    def get_team_by_id(self, db: Session, team_id: str) -> Optional[TeamRead]:
        """Gets a team by its ID, including members."""
        logger.debug(f"Fetching team with id: {team_id}")
        db_team = self.team_repo.get_with_members(db, team_id)
        if not db_team:
            return None
        return self._convert_db_to_read_model(db_team, db)

    def get_all_teams(
        self,
        db: Session,
        skip: int = 0,
        limit: Optional[int] = None,
        domain_id: Optional[str] = None,
        domain_ids: Optional[List[str]] = None,
    ) -> List[TeamRead]:
        """Gets a list of all teams, optionally filtered by domain(s) (any-of)."""
        logger.debug(f"Fetching teams with skip={skip}, limit={limit}, domain_id={domain_id}, domain_ids={domain_ids}")
        db_teams = self.team_repo.get_multi_with_members(
            db, skip=skip, limit=limit, domain_id=domain_id, domain_ids=domain_ids
        )
        return self._convert_many_to_read_models(db, db_teams)

    def get_teams_summary(
        self, db: Session, domain_id: Optional[str] = None, domain_ids: Optional[List[str]] = None
    ) -> List[TeamSummary]:
        """Gets a summary list of teams for dropdowns/selection."""
        logger.debug(f"Fetching teams summary for domain_id={domain_id}, domain_ids={domain_ids}")
        db_teams = self.team_repo.get_multi_with_members(
            db, domain_id=domain_id, domain_ids=domain_ids
        )
        domains_map = entity_domain_repo.get_domains_for_entities(
            db, entity_type="team", entity_ids=[t.id for t in db_teams]
        )
        return [self._convert_db_to_summary_model(t, domains_map.get(t.id, [])) for t in db_teams]

    def get_teams_by_domain(self, db: Session, domain_id: str) -> List[TeamRead]:
        """Gets all teams that include this domain (primary or additional)."""
        db_teams = self.team_repo.get_teams_by_domain(db, domain_id)
        return self._convert_many_to_read_models(db, db_teams)

    def get_standalone_teams(self, db: Session) -> List[TeamRead]:
        """Gets all standalone teams (zero domain assignments)."""
        db_teams = self.team_repo.get_standalone_teams(db)
        return self._convert_many_to_read_models(db, db_teams)

    def get_teams_for_user(
        self, db: Session, user_identifier: str, user_groups: Optional[List[str]] = None
    ) -> List[TeamRead]:
        """Gets all teams where a user is a member (either directly or via group)."""
        db_teams = self.team_repo.get_teams_for_user(db, user_identifier, user_groups)
        return self._convert_many_to_read_models(db, db_teams)

    def get_role_override_members_for_user(
        self, db: Session, user_identifier: str, user_groups: Optional[List[str]] = None
    ) -> List[TeamMemberDb]:
        """Member entries with a role override that could apply to the user (#1453).

        For permission resolution: one indexed query, no teams and no read-model
        conversion. ``team_role_overrides`` decides which of them apply.
        """
        return self.team_member_repo.get_role_overrides_for_user(db, user_identifier, user_groups)

    def group_role_override_entries(self, db: Session) -> List[tuple]:
        """``(team name, group, role)`` for every group entry that carries a role override."""
        return self._role_override_entries(db, "group")

    def user_role_override_entries_without_email(self, db: Session) -> List[tuple]:
        """``(team name, identifier, role)`` for user entries with an override whose identifier has no ``@``.

        Usually a group saved as a user entry. Since entries match by type (#1245),
        such an entry applies only to a user with that exact identifier.
        """
        return [e for e in self._role_override_entries(db, "user") if "@" not in (e[1] or "")]

    def _role_override_entries(self, db: Session, member_type: str) -> List[tuple]:
        rows = (
            db.query(TeamDb.name, TeamMemberDb.member_identifier, AppRoleDb.name)
            .join(TeamMemberDb, TeamMemberDb.team_id == TeamDb.id)
            .join(AppRoleDb, AppRoleDb.id == TeamMemberDb.app_role_override_id)
            .filter(TeamMemberDb.member_type == member_type)
            .order_by(TeamDb.name, TeamMemberDb.member_identifier)
            .all()
        )
        return [(name, ident, role) for name, ident, role in rows]

    def update_team(self, db: Session, team_id: str, team_in: TeamUpdate, current_user_id: str) -> Optional[TeamRead]:
        """Updates an existing team."""
        logger.debug(f"Attempting to update team with id: {team_id}")

        db_team = self.team_repo.get(db, team_id)
        if not db_team:
            raise NotFoundError(f"Team with id '{team_id}' not found.")

        # Check for name conflicts if name is being updated
        if team_in.name and team_in.name != db_team.name:
            existing_team = self.team_repo.get_by_name(db, name=team_in.name)
            if existing_team:
                raise ConflictError(f"Team with name '{team_in.name}' already exists.")

        update_data = team_in.model_dump(exclude_unset=True)
        update_data['updated_by'] = current_user_id

        # Extract tags + domains before serialization
        tags_data = update_data.get('tags')
        domains_provided = 'domain_ids' in update_data
        domain_ids = update_data.get('domain_ids') or []
        primary_domain_id = self._normalize_primary_domain(domain_ids, update_data.get('primary_domain_id'))
        self._serialize_list_fields(update_data)

        try:
            updated_db_team = self.team_repo.update(db=db, db_obj=db_team, obj_in=update_data)
            db.flush()
            db.refresh(updated_db_team)

            # Replace domain assignments if the caller supplied domain_ids (empty clears them)
            if domains_provided:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="team", entity_id=updated_db_team.id,
                    domain_ids=domain_ids, primary_domain_id=primary_domain_id,
                    assigned_by=current_user_id,
                )

            # Handle tags if provided
            if tags_data is not None:  # Allow empty list to clear tags
                # Convert string tags to AssignedTagCreate objects
                tag_creates = []
                for tag in tags_data:
                    if isinstance(tag, str):
                        tag_creates.append(AssignedTagCreate(tag_fqn=tag))
                    elif isinstance(tag, dict):
                        tag_creates.append(AssignedTagCreate(**tag))

                self.tags_manager.set_tags_for_entity(
                    db, entity_id=updated_db_team.id, entity_type="team",
                    tags=tag_creates, user_email=current_user_id
                )

            logger.info(f"Successfully updated team '{updated_db_team.name}' (id: {team_id})")
            # Re-index so renames/description edits don't stay stale in global search (#919 review).
            self._update_search_index(updated_db_team)
            return self._convert_db_to_read_model(updated_db_team, db)
        except IntegrityError as e:
            db.rollback()
            logger.warning(f"Integrity error updating team {team_id}: {e}")
            if "unique constraint" in str(e).lower():
                raise ConflictError(f"Team name '{team_in.name}' is already in use.")
            raise
        except Exception as e:
            db.rollback()
            logger.exception(f"Error updating team {team_id}: {e}")
            raise

    def delete_team(self, db: Session, team_id: str) -> Optional[TeamRead]:
        """Deletes a team by its ID."""
        logger.debug(f"Attempting to delete team with id: {team_id}")

        db_team = self.team_repo.get_with_members(db, team_id)
        if not db_team:
            raise NotFoundError(f"Team with id '{team_id}' not found.")

        read_model = self._convert_db_to_read_model(db_team, db)

        try:
            entity_domain_repo.remove_all_for_entity(db, entity_type="team", entity_id=team_id)
            self.team_repo.remove(db=db, id=team_id)
            logger.info(f"Successfully deleted team '{read_model.name}' (id: {team_id})")
            # Remove from the global search index so a deleted team isn't still findable (#919 review).
            self._notify_index_remove(f"team::{team_id}")
            return read_model
        except Exception as e:
            db.rollback()
            logger.exception(f"Error deleting team {team_id}: {e}")
            raise

    # Team Member operations
    def add_team_member(self, db: Session, team_id: str, member_in: TeamMemberCreate, current_user_id: str) -> TeamMemberRead:
        """Adds a member to a team."""
        logger.debug(f"Adding member {member_in.member_identifier} to team {team_id}")

        # Check if team exists
        db_team = self.team_repo.get(db, team_id)
        if not db_team:
            raise NotFoundError(f"Team with id '{team_id}' not found.")

        # Check if member already exists (identifiers match ignoring case, like the
        # member set replace and the team lookup)
        key = (member_in.member_identifier or "").strip().lower()
        if any(
            (m.member_identifier or "").strip().lower() == key
            for m in self.team_member_repo.get_members_by_team(db, team_id)
        ):
            raise ConflictError(f"Member '{member_in.member_identifier}' is already in team '{db_team.name}'.")

        db_obj_data = member_in.model_dump(exclude={'app_role_override'})
        db_obj_data['member_identifier'] = (member_in.member_identifier or "").strip()
        db_obj_data['team_id'] = team_id
        db_obj_data['added_by'] = current_user_id
        role_name = (member_in.app_role_override or "").strip() or None
        role_id = self._role_id(self._role_ids_by_name(db, [role_name]), role_name)
        db_obj_data['app_role_override_id'] = role_id

        db_member = TeamMemberDb(**db_obj_data)
        self._store_group_ids(db_member)

        try:
            db.add(db_member)
            db.flush()
            db.refresh(db_member)
            logger.info(f"Successfully added member '{member_in.member_identifier}' to team '{db_team.name}'")
            return TeamMemberRead.model_validate(db_member)
        except Exception as e:
            db.rollback()
            logger.exception(f"Error adding member to team: {e}")
            raise

    @staticmethod
    def _group_ids(member_type: object, identifier: Optional[str]) -> tuple[Optional[str], Optional[str]]:
        """A group member's workspace id and IdP id (#1789); ``(None, None)`` for a user,
        or for a group the workspace can't resolve (it's stored by its name only)."""
        kind = getattr(member_type, 'value', member_type)
        if str(kind or '').lower() != 'group' or not (identifier or '').strip():
            return None, None
        from src.common.group_membership import get_group_directory

        ref = get_group_directory().find(identifier)
        if ref is None:
            logger.warning(
                "Team group %s not resolved in the workspace: stored by its name only", identifier,
            )
            return None, None
        return ref.group_id, ref.external_id

    def _store_group_ids(self, db_member: TeamMemberDb) -> None:
        """Keep a member's group ids in step with its type (#1789): cleared for a user, looked
        up for a group that has none yet (new, a user before, or stored by its name only).

        Only the two group-id columns are written; the role override is left to the caller.
        """
        kind = str(getattr(db_member.member_type, 'value', db_member.member_type) or '').lower()
        if kind != 'group':
            db_member.member_group_id = db_member.member_group_external_id = None
        elif not db_member.member_group_id:
            db_member.member_group_id, db_member.member_group_external_id = (
                self._group_ids(kind, db_member.member_identifier)
            )

    def update_team_member(self, db: Session, team_id: str, member_id: str, member_in: TeamMemberUpdate, current_user_id: str) -> Optional[TeamMemberRead]:
        """Updates a team member."""
        logger.debug(f"Updating team member {member_id} in team {team_id}")

        db_member = self.team_member_repo.get(db, member_id)
        if not db_member or db_member.team_id != team_id:
            raise NotFoundError(f"Team member with id '{member_id}' not found in team '{team_id}'.")

        update_data = member_in.model_dump(exclude_unset=True)
        if 'app_role_override' in update_data:
            name = (update_data.pop('app_role_override') or '').strip() or None
            update_data['app_role_override_id'] = self._role_id(self._role_ids_by_name(db, [name]), name)

        try:
            updated_db_member = self.team_member_repo.update(db=db, db_obj=db_member, obj_in=update_data)
            db.flush()
            db.refresh(updated_db_member)
            logger.info(f"Successfully updated team member '{updated_db_member.member_identifier}'")
            return TeamMemberRead.model_validate(updated_db_member)
        except Exception as e:
            db.rollback()
            logger.exception(f"Error updating team member: {e}")
            raise

    def remove_team_member(self, db: Session, team_id: str, member_identifier: str) -> bool:
        """Removes a member from a team."""
        logger.debug(f"Removing member {member_identifier} from team {team_id}")

        try:
            removed_member = self.team_member_repo.remove_by_team_and_member(
                db, team_id=team_id, member_identifier=member_identifier
            )
            if removed_member:
                logger.info(f"Successfully removed member '{member_identifier}' from team")
                return True
            else:
                logger.warning(f"Member '{member_identifier}' not found in team '{team_id}'")
                return False
        except Exception as e:
            db.rollback()
            logger.exception(f"Error removing team member: {e}")
            raise

    def get_team_members(self, db: Session, team_id: str) -> List[TeamMemberRead]:
        """Gets all members of a team."""
        db_members = self.team_member_repo.get_members_by_team(db, team_id)
        return [TeamMemberRead.model_validate(member) for member in db_members]

    @staticmethod
    def validate_member_set(members_in: List[TeamMemberCreate]) -> List[TeamMemberCreate]:
        """Trim identifiers and overrides; reject blanks and case-insensitive duplicates."""
        cleaned: List[TeamMemberCreate] = []
        seen = set()
        for member in members_in:
            identifier = member.member_identifier.strip()
            if not identifier:
                raise InvalidMemberSetError("Member identifier must not be empty.")
            if identifier.lower() in seen:
                raise InvalidMemberSetError(f"Member '{identifier}' is listed more than once.")
            seen.add(identifier.lower())
            cleaned.append(member.model_copy(update={
                "member_identifier": identifier,
                "app_role_override": (member.app_role_override or "").strip() or None,
            }))
        return cleaned

    def current_member_set(self, db: Session, team_id: str) -> List[TeamMemberCreate]:
        return [
            TeamMemberCreate(
                member_type=m.member_type,
                member_identifier=m.member_identifier,
                app_role_override=m.app_role_override,
            )
            for m in self.team_member_repo.get_members_by_team(db, team_id)
        ]

    def replace_team_members(
        self, db: Session, team_id: str, members_in: List[TeamMemberCreate], current_user_id: str
    ) -> List[TeamMemberRead]:
        """Make the team's members exactly ``members_in``, touching only rows that changed.

        Identifiers match case-insensitively, like the membership lookup used for authorization.
        Flushes but does not commit, so the caller applies the whole set in one transaction.
        """
        db_team = self.team_repo.get(db, team_id)
        if not db_team:
            raise NotFoundError(f"Team with id '{team_id}' not found.")

        desired = {m.member_identifier.lower(): m for m in self.validate_member_set(members_in)}
        role_ids = self._role_ids_by_name(db, [m.app_role_override for m in desired.values()])
        existing: dict = {}
        for db_member in self.team_member_repo.get_members_by_team(db, team_id):
            key = db_member.member_identifier.lower()
            if key in existing:
                # No unique constraint on (team_id, member_identifier); collapse duplicates so the
                # resulting set is exact and a stale override can't linger on a twin row.
                db.delete(db_member)
            else:
                existing[key] = db_member

        for key, db_member in existing.items():
            if key not in desired:
                db.delete(db_member)

        for key, member in desired.items():
            db_member = existing.get(key)
            if db_member is None:
                db.add(TeamMemberDb(
                    team_id=team_id,
                    member_type=member.member_type.value,
                    member_identifier=member.member_identifier,
                    app_role_override_id=self._role_id(role_ids, member.app_role_override),
                    added_by=current_user_id,
                ))
                continue
            db_member.member_identifier = member.member_identifier
            db_member.member_type = member.member_type.value
            db_member.app_role_override_id = self._role_id(role_ids, member.app_role_override)
            # The name is read through the relationship: reload it with the new id
            db.expire(db_member, ["app_role"])

        db.flush()
        # The group ids in a pass of their own, after the set is written, so the
        # loop above only writes the identifier, type and role override
        for db_member in self.team_member_repo.get_members_by_team(db, team_id):
            self._store_group_ids(db_member)
        db.flush()
        logger.info(
            "Replaced members of team '%s': %d added, %d removed, %d kept",
            db_team.name,
            len(desired.keys() - existing.keys()),
            len(existing.keys() - desired.keys()),
            len(desired.keys() & existing.keys()),
        )
        return self.get_team_members(db, team_id)

    def team_roles_with_members(
        self,
        db: Session,
        team_id: str,
        members: List[TeamMemberCreate],
        user_identifier: str,
        user_groups: Optional[List[str]] = None,
    ) -> List[str]:
        """The role ids of the team role overrides that would apply to the user if ``team_id`` had ``members``.

        Mirrors request authorization (``lookup_user_team_roles``): the entries of the
        user's teams, with ``team_id``'s members swapped in (or added, when the user
        isn't in it yet). Names that match no role grant nothing.
        """
        groups = list(user_groups or [])
        # Names are trimmed as on save (add/update/replace), so the lookup matches what gets stored
        overrides = [(m, (m.app_role_override or "").strip() or None) for m in members]
        role_ids = self._role_ids_by_name(db, [name for _, name in overrides])
        others = [
            m for m in self.team_member_repo.get_role_overrides_for_user(db, user_identifier, groups)
            if m.team_id != team_id
        ]
        swapped = [
            SimpleNamespace(
                member_type=m.member_type,
                member_identifier=m.member_identifier,
                app_role_override_id=role_ids.get(name) if name else None,
            )
            for m, name in overrides
        ]
        return team_role_overrides(others + swapped, user_identifier, groups)

    @staticmethod
    def _role_ids_by_name(db: Session, names: Iterable[Optional[str]]) -> Dict[str, str]:
        """Role id by exact role name, for the names given. The first role wins if names repeat."""
        wanted = {n for n in names if n}
        if not wanted:
            return {}
        ids: Dict[str, str] = {}
        for role_id, name in db.query(AppRoleDb.id, AppRoleDb.name).filter(AppRoleDb.name.in_(wanted)).order_by(AppRoleDb.id).all():
            ids.setdefault(name, role_id)
        return ids

    @staticmethod
    def _role_id(role_ids: Dict[str, str], name: Optional[str]) -> Optional[str]:
        """The stored id for an override name: None for no override, refused for a name matching no role."""
        if not name:
            return None
        if name not in role_ids:
            raise InvalidMemberSetError(f"Role override '{name}' matches no app role.")
        return role_ids[name]


# Singleton instance
teams_manager = TeamsManager()