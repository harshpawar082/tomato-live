"""The order lifecycle. Any move that is not listed here is illegal.

    PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED
       \\          \\         \\
        +----------+---------+--> CANCELLED

Cancellation rules:
  - PLACED:    the customer, the restaurant or an admin can cancel.
  - ACCEPTED:  only the restaurant or an admin (food is already being made).
  - READY:     only an admin.
  - PICKED_UP and later: nobody. The food is on its way.
"""

from app.errors import ApiError

STATUSES = ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED")

# (from_status, to_status) -> roles allowed to make that move
ALLOWED_TRANSITIONS = {
    ("PLACED", "ACCEPTED"): ("restaurant", "admin"),
    ("ACCEPTED", "READY"): ("restaurant", "admin"),
    ("READY", "PICKED_UP"): ("rider", "admin"),
    ("PICKED_UP", "DELIVERED"): ("rider", "admin"),
    ("PLACED", "CANCELLED"): ("customer", "restaurant", "admin"),
    ("ACCEPTED", "CANCELLED"): ("restaurant", "admin"),
    ("READY", "CANCELLED"): ("admin",),
}

# Which timestamp column to fill when an order enters a status.
TIMESTAMP_COLUMN = {
    "ACCEPTED": "accepted_at",
    "READY": "ready_at",
    "PICKED_UP": "picked_up_at",
    "DELIVERED": "delivered_at",
    "CANCELLED": "cancelled_at",
}


def check_transition(current_status, new_status, role):
    """Raises ApiError if this role may not move the order from current to new."""
    if new_status not in STATUSES:
        raise ApiError(400, "VALIDATION_ERROR", "Unknown status: " + new_status)

    key = (current_status, new_status)
    if key not in ALLOWED_TRANSITIONS:
        raise ApiError(
            409,
            "ILLEGAL_TRANSITION",
            "Cannot move an order from " + current_status + " to " + new_status,
            {"from": current_status, "to": new_status},
        )

    allowed_roles = ALLOWED_TRANSITIONS[key]
    if role not in allowed_roles:
        raise ApiError(
            403,
            "FORBIDDEN",
            "Role '" + role + "' cannot move an order from " + current_status + " to " + new_status,
            {"from": current_status, "to": new_status, "allowed_roles": list(allowed_roles)},
        )
