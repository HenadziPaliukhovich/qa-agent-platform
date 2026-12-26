"""For an operator when no lead can log in: python -m backend.services.qa_task_api.reset_password USERNAME"""
import sys

from backend.services.qa_task_api import db
from backend.services.qa_task_api.auth import _temporary_password, hash_password


def reset(username: str) -> str | None:
    """Give the user a temporary password, access and the role lead. None when there is no such user."""
    password = _temporary_password()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update users set password_hash = %s, must_change_password = true, active = true, role = 'lead'
                where lower(username) = lower(%s) returning user_id
                """,
                (hash_password(password), username),
            )
            row = cur.fetchone()
            if not row:
                return None
            cur.execute("delete from sessions where user_id = %s", row)
            cur.execute("delete from login_failures where username = lower(%s)", (username,))
        conn.commit()
    return password


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    new_password = reset(sys.argv[1])
    if not new_password:
        sys.exit(f"There is no user {sys.argv[1]}")
    print(f"Temporary password of {sys.argv[1]}: {new_password}")
