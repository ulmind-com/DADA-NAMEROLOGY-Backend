"""What the privacy policy promises about deleting an account."""

from app.api.v1 import auth
from app.core.security import create_access_token
from app.db.mongo import DB, get_database
from app.models.models import Report, ReportType, User


def test_deleting_my_account_removes_everything_of_mine(client, monkeypatch):
    gone = []
    monkeypatch.setattr(auth, "destroy", lambda pid, resource_type="image": gone.append((pid, resource_type)))
    db = DB(get_database())
    me = db.users.insert(User(email="leaving@example.com", avatar_public_id="face"))
    other = db.users.insert(User(email="staying@example.com"))
    for owner, pdf in ((me, "pdf-1"), (me, None), (other, "pdf-2")):
        db.reports.insert(Report(user_id=owner.id, type=ReportType.name, pdf_public_id=pdf))
        db.raw["places_used"].update_one(
            {"_id": f"{owner.id}:2026-12-24"}, {"$set": {"places": ["24.0,87.6"]}}, upsert=True
        )

    headers = {"Authorization": f"Bearer {create_access_token(me.id)}"}
    assert client.delete("/api/v1/auth/me", headers=headers).status_code == 204

    assert ("face", "image") in gone and ("pdf-1", "raw") in gone and len(gone) == 2
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert db.raw["reports"].count_documents({"user_id": me.id}) == 0
    assert db.raw["reports"].count_documents({"user_id": other.id}) == 1
    left = [d["_id"] for d in db.raw["places_used"].find()]
    assert not any(i.startswith(me.id) for i in left) and any(i.startswith(other.id) for i in left)
