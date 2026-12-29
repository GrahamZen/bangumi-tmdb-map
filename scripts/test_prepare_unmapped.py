"""prepare.py 把「近期播出的集还没对上 TMDB」的条目排进每天的任务. python3 -m unittest discover -s scripts"""
import os
import tempfile
import unittest

import prepare

TODAY = "2026-12-29"


def ep(sort, airdate, etype=0):
    return {"id": int(sort * 10), "type": etype, "sort": float(sort), "name": "", "nameCN": "", "airdate": airdate}


class UnmappedEpisodeTest(unittest.TestCase):
    def unmapped(self, spec, episodes):
        return prepare.has_unmapped_recent_episode(spec, episodes, TODAY)

    def test_episodes_released_together_are_unmapped_when_only_the_first_is_covered(self):
        episodes = [ep(n, "2026-12-27") for n in range(1, 8)] + [ep(8, "2027-01-08")]
        self.assertTrue(self.unmapped("1:S1E1", episodes))
        # 第 8 集还没播, 不算
        self.assertFalse(self.unmapped("1-7:S1E1", episodes))

    def test_finale_missing_from_the_spec_is_unmapped(self):
        episodes = [ep(11, "2026-12-20"), ep(12, "2026-12-27")]
        self.assertTrue(self.unmapped("1-11:S1E1", episodes))
        self.assertFalse(self.unmapped("1-11:S1E1 12:S1E13", episodes))

    def test_continuation_covers_every_later_episode(self):
        self.assertFalse(self.unmapped("S3E1", [ep(25, "2026-12-28")]))

    def test_half_episodes_are_compared_by_number(self):
        episodes = [ep(12.5, "2026-12-27")]
        self.assertTrue(self.unmapped("1-12:S1E1", episodes))
        self.assertFalse(self.unmapped("1-12:S1E1 12.5:S0E1", episodes))

    def test_specials_do_not_count_either_way(self):
        # 特别篇编码里的集号不当成本篇的; 没对上的特别篇也不触发
        self.assertTrue(self.unmapped("1:S1E1 SP2:S0E1", [ep(2, "2026-12-27")]))
        self.assertFalse(self.unmapped("1:S1E1", [ep(1, "2026-12-27"), ep(1, "2026-12-27", etype=1)]))

    def test_only_episodes_of_the_last_thirty_days_count(self):
        self.assertTrue(self.unmapped("1:S1E1", [ep(2, "2026-11-29")]))
        self.assertFalse(self.unmapped("1:S1E1", [ep(2, "2026-11-28")]))
        self.assertFalse(self.unmapped("1:S1E1", [ep(2, "")]))

    def test_hit_with_unmapped_episode_is_due_every_day(self):
        hit = {"checked": "2026-12-28", "status": "hit", "hash": "x", "fails": 0}
        self.assertIsNone(prepare.due_bucket(hit, "x", "2026-12-27", TODAY, 1))
        self.assertEqual(2, prepare.due_bucket(hit, "x", "2026-12-27", TODAY, 1, unmapped=True))
        # 输入变了的照旧排在它前面
        self.assertEqual(1, prepare.due_bucket(hit, "y", "2026-12-27", TODAY, 1, unmapped=True))

    def test_specs_are_read_from_automatic_rows_with_an_episode_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "map.tsv")
            with open(path, "w", encoding="utf-8") as f:
                f.write("# header\n1\ttv/1\t/a.jpg\ttv/1\tauto\t1:S1E1\t\t\t\n2\ttv/2\t/b.jpg\ttv/2\tauto\t\t\t\t\n"
                        "3\ttv/3\t/c.jpg\ttv/3\tmanual\t\t\t\t\n")
            self.assertEqual({1: "1:S1E1"}, prepare.episode_specs(path))
            self.assertEqual({}, prepare.episode_specs(path + ".none"))


if __name__ == "__main__":
    unittest.main()
