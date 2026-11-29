"""
In-app notifications to a set of people.

Request and site-visit events often tell several groups at once: the
requester, the organization's leaders, the field officer. One person can
be in more than one group (a leader who is also the requester), and the
person who acted should not be told about their own action. notify()
takes the recipients as a set, drops the actor and anyone already told,
and adds one Notification each. The caller commits.

    told = notify([req.user_id], msg, 'Request Update', actor_id=me,
                  request_id=req.request_id)
    notify(active_leader_ids(req.organization_id), other_msg,
           'Request Update', actor_id=me, exclude=told,
           request_id=req.request_id)
"""

from app.extensions import db
from app.models import Notification, User


def notify(user_ids, message, notification_type, actor_id=None, exclude=(),
           **links):
    """
    One notification per distinct recipient, never the actor nor anyone
    in exclude. links are Notification columns such as request_id,
    visit_id or site_id. Returns the set of user ids told.
    """
    skip = set(exclude) | {actor_id, None}
    told = {uid for uid in user_ids if uid not in skip}
    for uid in sorted(told):
        db.session.add(Notification(
            user_id=uid, notification_type=notification_type,
            message=message, is_read=False, **links,
        ))
    return told


def active_leader_ids(organization_id):
    """User ids of every active leader of the organization."""
    if not organization_id:
        return set()
    return {u for (u,) in db.session.query(User.user_id).filter(
        User.organization_id == organization_id,
        User.org_role == 'leader',
        User.org_status == 'active',
    )}
