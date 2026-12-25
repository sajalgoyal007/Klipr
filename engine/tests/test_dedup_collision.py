import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db import _fingerprint, _topics_collide


class DedupCollisionTests(unittest.TestCase):
    def test_wikipedia_namespace_does_not_collide_unrelated_topics(self):
        apollo = {
            "id": 757,
            "title": "Apollo_program",
            "source_video_id": "wikipedia:wikipedia:1225:1968:apollo-program",
        }
        ic814 = {
            "id": 10,
            "title": "Indian_Airlines_Flight_814",
            "source_video_id": "wikipedia-wikipedia-1224-1999-indian-airlines-fl",
        }
        self.assertFalse(_topics_collide(_fingerprint(apollo), _fingerprint(ic814)))

    def test_wikipedia_namespace_does_not_collide_beagle_or_webb_with_ic814(self):
        ic814_fp = _fingerprint({
            "title": "Indian_Airlines_Flight_814",
            "source_video_id": "wikipedia-wikipedia-1224-1999-indian-airlines-fl",
        })
        beagle = _fingerprint({
            "title": "Beagle_2",
            "source_video_id": "wikipedia:wikipedia:1225:2003:beagle-2",
        })
        webb = _fingerprint({
            "title": "James_Webb_Space_Telescope",
            "source_video_id": "wikipedia:wikipedia:1225:2021:james-webb-space-t",
        })
        self.assertFalse(_topics_collide(beagle, ic814_fp))
        self.assertFalse(_topics_collide(webb, ic814_fp))

    def test_same_subject_wikipedia_ideas_still_collide(self):
        apollo_a = _fingerprint({
            "title": "Apollo_program",
            "source_video_id": "wikipedia:wikipedia:1225:1968:apollo-program",
            "metadata": {"fact_packet": {"topic": "Apollo program Moon mission"}},
        })
        apollo_b = _fingerprint({
            "title": "Apollo program Moon mission",
            "source_video_id": "wikipedia:wikipedia:0101:1969:apollo-program-moon",
            "metadata": {"fact_packet": {"topic": "Apollo program Moon mission"}},
        })
        self.assertTrue(_topics_collide(apollo_a, apollo_b))

        ic814_a = _fingerprint({
            "title": "Indian Airlines Flight 814 Hijacking",
            "source_video_id": "wikipedia:wikipedia:1224:1999:indian-airlines-fl",
            "metadata": {"fact_packet": {"topic": "Indian Airlines Flight 814 hijacking Kandahar"}},
        })
        ic814_b = _fingerprint({
            "title": "Kandahar hijack of Indian Airlines Flight 814",
            "source_video_id": "wikipedia:wikipedia:0101:2000:indian-airlines-flight-814-kandahar",
            "metadata": {"fact_packet": {"topic": "Indian Airlines Flight 814 hijacking Kandahar"}},
        })
        self.assertTrue(_topics_collide(ic814_a, ic814_b))

    def test_story_key_collision_still_works(self):
        a = _fingerprint({
            "title": "Some title",
            "source_video_id": "youtube:abc123",
            "canonical_topic": "Konark Sun Temple",
            "central_claim": "Stone chariot has carved wheels",
            "payoff": "A temple built as a chariot",
        })
        b = _fingerprint({
            "title": "Different title",
            "source_video_id": "rss:def456",
            "canonical_topic": "Konark Sun Temple",
            "central_claim": "Stone chariot has carved wheels",
            "payoff": "A temple built as a chariot",
        })
        self.assertTrue(_topics_collide(a, b))

    def test_exact_source_video_id_still_collides(self):
        a = _fingerprint({"title": "A", "source_video_id": "wikipedia:wikipedia:1225:1968:apollo-program"})
        b = _fingerprint({"title": "B different", "source_video_id": "wikipedia:wikipedia:1225:1968:apollo-program"})
        self.assertTrue(_topics_collide(a, b))


if __name__ == "__main__":
    unittest.main()
