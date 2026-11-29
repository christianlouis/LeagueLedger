from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db_init import disable_known_demo_passwords, get_password_hash, pwd_context
from app.models import Base, User


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def test_published_demo_passwords_are_removed_and_others_kept():
    db = _session()
    db.add_all([
        User(username="admin", email="a@example.org", hashed_password=get_password_hash("password")),
        User(username="sarah_johnson", email="s@example.org", hashed_password=get_password_hash("password123")),
        User(username="mike_peters", email="m@example.org", hashed_password=get_password_hash("a-real-secret-pw")),
        User(username="someone_else", email="o@example.org", hashed_password=get_password_hash("password")),
        User(username="robert_brown", email="r@example.org", hashed_password=None),
    ])
    db.commit()

    assert sorted(disable_known_demo_passwords(db)) == ["admin", "sarah_johnson"]

    by_name = {u.username: u for u in db.query(User).all()}
    assert by_name["admin"].hashed_password is None
    assert by_name["sarah_johnson"].hashed_password is None
    assert pwd_context.verify("a-real-secret-pw", by_name["mike_peters"].hashed_password)
    # Only the seeded usernames are checked.
    assert by_name["someone_else"].hashed_password is not None
    assert by_name["robert_brown"].hashed_password is None
    # Idempotent.
    assert disable_known_demo_passwords(db) == []
