"""Achievement-only QR codes book no points (#299)."""
from app.models import QRCode
from app.redemptions import code_points


def test_achievement_only_code_books_no_points():
    assert code_points(QRCode(points=5, is_achievement_only=True)) == 0
    assert code_points(QRCode(points=5, is_achievement_only=False)) == 5
    assert code_points(QRCode(points=None, is_achievement_only=False)) == 0
