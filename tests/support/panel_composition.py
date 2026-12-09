"""Exercise the installed signed composition and publication boundaries."""

from sentinel.panel import composition, projection_service


def compose_and_publish(database_url, owner_id, state_dir, instance, prior_failed=False):
    composition.collect(database_url, owner_id, state_dir, instance)
    return projection_service.publish_once(database_url, owner_id, state_dir, instance, prior_failed)
