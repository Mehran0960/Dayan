from __future__ import annotations

from dayan_engine.video_fingerprint import ALGORITHM, find_near_duplicate, perceptual_hash_image


def test_perceptual_hash_is_stable_for_the_same_frame():
    from io import BytesIO
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (160, 90), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, 70, 75), fill="black")
    draw.ellipse((90, 12, 145, 68), fill="gray")
    output = BytesIO()
    image.save(output, format="PNG")
    encoded = output.getvalue()

    assert perceptual_hash_image(encoded) == perceptual_hash_image(encoded)


def test_find_near_duplicate_accepts_four_of_five_similar_frames():
    baseline = ["0000000000000000", "1111111111111111", "2222222222222222", "3333333333333333", "4444444444444444"]
    current = ["0000000000000003", "1111111111111117", "222222222222222a", "333333333333333f", "ffffffffffffffff"]
    fingerprint = {"algorithm": ALGORITHM, "sha256": "new-file", "frame_hashes": current}
    history = [{
        "source_message_id": 21731,
        "product_code": "49741",
        "fingerprint": {"algorithm": ALGORITHM, "sha256": "old-file", "frame_hashes": baseline},
    }]

    match = find_near_duplicate(fingerprint, history)

    assert match is not None
    assert match["source_message_id"] == 21731
    assert match["match_type"] == "perceptual_frames"


def test_find_near_duplicate_does_not_match_unrelated_frames():
    fingerprint = {"algorithm": ALGORITHM, "sha256": "new-file", "frame_hashes": ["0000000000000000"] * 5}
    history = [{
        "source_message_id": 21800,
        "fingerprint": {"algorithm": ALGORITHM, "sha256": "other-file", "frame_hashes": ["ffffffffffffffff"] * 5},
    }]

    assert find_near_duplicate(fingerprint, history) is None


def test_find_near_duplicate_matches_exact_file_hash():
    fingerprint = {"algorithm": ALGORITHM, "sha256": "same-file", "frame_hashes": ["0000000000000000"] * 5}
    history = [{
        "source_message_id": 21801,
        "fingerprint": {"algorithm": ALGORITHM, "sha256": "same-file", "frame_hashes": ["ffffffffffffffff"] * 5},
    }]

    match = find_near_duplicate(fingerprint, history)

    assert match is not None
    assert match["match_type"] == "exact_sha256"
