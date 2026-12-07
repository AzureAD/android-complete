# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""
Restricted CRI (Critical/Restricted Incident) access checker.

Mirrors DRICopilot's RestrictedCRIAccessChecker:
- Checks if an incident is restricted via Kusto
- Verifies user has access via team membership ACL
- Uses OBO-exchanged Kusto token for user-delegated queries

New-format incident IDs require a delegated identity; missing delegation denies access.
"""

import logging
import re
from typing import Optional

from azure.kusto.data import KustoClient, KustoConnectionStringBuilder
from azure.kusto.data.response import KustoResponseDataSet
from azure.kusto.data import ClientRequestProperties

logger = logging.getLogger("android_dri_mcp_server.restricted_cri_checker")

_ICM_CLUSTER = "https://icmcluster.kusto.windows.net"
_ICM_DATABASE = "IcMDataWarehouse"


def validate_incident_id(incident_id: str) -> str:
    """Require a positive ASCII incident ID that fits a Kusto long."""
    if (not isinstance(incident_id, str)
            or not re.fullmatch(r"[0-9]{1,19}", incident_id)
            or not 0 < int(incident_id) <= 9223372036854775807):
        raise ValueError("incident_id must be a positive numeric ID of at most 19 digits")
    return str(int(incident_id))


def _is_old_format_id(incident_id: str) -> bool:
    """IDs with <14 digits use the old format and cannot be restricted."""
    normalized = incident_id.lstrip("0") or "0"
    return len(normalized) < 14


def _build_kusto_client(kusto_token: str) -> KustoClient:
    """Build a Kusto client using a pre-acquired Bearer token."""
    kcsb = KustoConnectionStringBuilder.with_aad_user_token_authentication(
        connection_string=_ICM_CLUSTER,
        user_token=kusto_token,
    )
    return KustoClient(kcsb)


def is_restricted(incident_id: str, kusto_token: str) -> bool:
    """
    Check if an incident is restricted using user-delegated Kusto access.

    Args:
        incident_id: The incident ID to check.
        kusto_token: OBO-exchanged Kusto token for the user.

    Returns:
        True if the incident is restricted, False otherwise.
    """
    incident_id = validate_incident_id(incident_id)
    if _is_old_format_id(incident_id):
        return False

    query = f"""
        IncidentsSnapshotV2
        | where IncidentId == {incident_id}
        | project IsRestricted
        | take 1
    """

    try:
        client = _build_kusto_client(kusto_token)
        response: KustoResponseDataSet = client.execute(_ICM_DATABASE, query)
        table = response.primary_results[0]
        if table.rows_count == 0:
            logger.warning("Restriction status unavailable for incident %s", incident_id)
            return True
        return table[0]["IsRestricted"] is not False
    except Exception as e:
        logger.error("Failed to check restriction for %s: %s", incident_id, e)
        # Fail closed — treat as restricted if we can't verify
        return True


def user_has_access(incident_id: str, user_email: str, kusto_token: str) -> bool:
    """
    Check if the user has access to a restricted incident via team membership.

    Mirrors DRICopilot's RestrictedCRIAccessChecker.has_access():
    - Checks if user is the owner
    - Checks if user is a team member (including virtual team mapping)
    - Checks if user is the creator
    - If incident is not actually restricted, always grants access

    Args:
        incident_id: The incident ID.
        user_email: The user's email (from JWT claims).
        kusto_token: OBO-exchanged Kusto token.

    Returns:
        True if the user has access, False otherwise.
    """
    incident_id = validate_incident_id(incident_id)
    if _is_old_format_id(incident_id):
        return True

    query = f"""
        declare query_parameters(myUser:string);
        let myIncidentId = {incident_id};
        let myUserName = tostring(split(myUser, "@")[0]);
        let IncidentMaterialized = materialize(
            IncidentsSnapshotV2 | where IncidentId == myIncidentId
        );
        let CurrentTeamId = toscalar(
            IncidentMaterialized | project OwningTeamId
        );
        let CurrentOwnerId = toscalar(
            IncidentMaterialized
            | where isnotempty(OwningContactId)
            | project ContactId = tolong(OwningContactId)
        );
        let CurrentOwner = Contacts
            | where ContactId == CurrentOwnerId
            | top 1 by ModifiedDate desc
            | summarize arg_max(ModifiedDate, EmailAddress) by ContactId;
        let Creator = IncidentMaterialized
            | where SourceCreatedBy =~ myUser or SourceCreatedBy =~ myUserName
            | project ModifiedDate, EmailAddress = myUser, ContactId = long(null);
        let NonRCriAccess = IncidentMaterialized
            | where not(IsRestricted) or isnull(IsRestricted)
            | project EmailAddress = myUser
            | lookup Contacts on $left.EmailAddress == $right.EmailAddress
            | summarize arg_max(ModifiedDate, EmailAddress) by ContactId;
        let StandardTeam = TeamsDedupView
            | where TeamId == CurrentTeamId
            | summarize by ReferencedTeamId;
        let TeamMembershipInner = TeamMembership
            | where TeamId == CurrentTeamId or TeamId in (StandardTeam)
            | summarize arg_max(TeamModifiedDate = ModifiedDate, Members)
            | extend Members = todynamic(Members)
            | mv-expand Members
            | extend ContactId = tolong(Members.ContactId)
            | lookup Contacts on $left.ContactId == $right.ContactId
            | summarize arg_max(ModifiedDate, EmailAddress) by ContactId;
        TeamMembershipInner
        | union (CurrentOwner)
        | union (NonRCriAccess)
        | union (Creator)
        | summarize arg_max(ModifiedDate, EmailAddress) by ContactId
        | where EmailAddress == myUser
    """

    try:
        client = _build_kusto_client(kusto_token)
        properties = ClientRequestProperties()
        properties.set_parameter("myUser", user_email)
        response: KustoResponseDataSet = client.execute(_ICM_DATABASE, query, properties)
        has_access = response.primary_results[0].rows_count > 0
        if not has_access:
            logger.warning(
                "User denied access to restricted incident %s", incident_id,
            )
        return has_access
    except Exception as e:
        logger.error("Failed ACL check on %s (%s)", incident_id, type(e).__name__)
        # Fail closed — deny access if we can't verify
        return False


def check_incident_access(
    incident_id: str,
    user_email: Optional[str],
    kusto_token: Optional[str],
) -> bool:
    """
    High-level access check for an incident.

    If OBO is unavailable, denies access to potentially restricted incidents.
    If OBO is available, checks restriction status and user ACL.

    Args:
        incident_id: The incident ID.
        user_email: The user's email from JWT claims.
        kusto_token: OBO-exchanged Kusto token, or None if OBO is disabled.

    Returns:
        True if access is allowed, False if denied.
    """
    incident_id = validate_incident_id(incident_id)
    # Old-format IDs cannot be restricted
    if _is_old_format_id(incident_id):
        return True

    if not kusto_token or not user_email:
        logger.warning("Cannot authorize incident %s without delegated identity", incident_id)
        return False

    # Check if incident is restricted
    if not is_restricted(incident_id, kusto_token):
        return True

    # Incident is restricted — check user access
    return user_has_access(incident_id, user_email, kusto_token)
