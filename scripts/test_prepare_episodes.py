"""prepare.py 交给匹配器的分集: 只留 app 分集列表里有的类型. python3 -m unittest discover -s scripts"""
import unittest

import prepare


def ep(etype, sort, eid, name="", airdate="2022-09-13"):
    return etype, float(sort), eid, name, airdate, ""


class AppEpisodesTest(unittest.TestCase):
    def test_keeps_main_story_and_specials_only(self):
        # 全季同日上线, Bangumi 另列了 OP、ED 与「其他」: 匹配器只该看到本篇与特别篇
        raw = [ep(0, 2, 102, "Like A Boy"), ep(3, 1, 301, "Let You Down"), ep(0, 1, 101, "Let You Down"),
               ep(2, 1, 201, "This Fffire"), ep(1, 1, 151, "SP"), ep(4, 1, 401), ep(5, 1, 501), ep(6, 1, 601)]
        eps = prepare.app_episodes(raw)
        self.assertEqual([101, 102, 151], [e["id"] for e in eps])
        self.assertEqual({"id": 101, "type": 0, "sort": 1.0, "name": "Let You Down", "nameCN": "",
                          "airdate": "2022-09-13"}, eps[0])

    def test_cap_counts_listed_episodes_only(self):
        raw = [ep(2, n, 10000 + n) for n in range(1, 5)] + [ep(0, n, n) for n in range(1, prepare.EPISODE_CAP + 2)]
        eps = prepare.app_episodes(raw)
        self.assertEqual(prepare.EPISODE_CAP, len(eps))
        self.assertTrue(all(e["type"] == 0 for e in eps))

    def test_dropped_types_change_the_input_hash(self):
        # 筛掉的类型不进指纹: 带 OP/ED 的条目指纹会变, 下一轮按「输入变了」重新匹配
        subject = {"name": "x", "name_cn": "", "date": "2022-09-13"}
        main = [ep(0, 1, 1, "a")]
        with_op = main + [ep(2, 1, 2, "op")]
        self.assertEqual(prepare.input_hash(subject, [], prepare.app_episodes(main), "2026-12-17"),
                         prepare.input_hash(subject, [], prepare.app_episodes(with_op), "2026-12-17"))


if __name__ == "__main__":
    unittest.main()
