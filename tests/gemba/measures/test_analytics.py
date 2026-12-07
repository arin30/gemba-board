import unittest

from gemba.measures.analytics import finding_pareto, pareto


class Analytics(unittest.TestCase):
    def test_tied_entries_rank_by_name_so_the_order_is_stable(self):
        # C-34: equal values keep one order on every run, by name.
        rows=[{"path":p,"cyclomatic":5} for p in ("b.py","c.py","a.py")]
        result=pareto(rows,metric="cyclomatic",expected_paths=[r["path"] for r in rows])
        self.assertEqual([r["name"] for r in result["rows"]],["a.py","b.py","c.py"])

    def test_a_ranking_names_files_only_by_a_normalized_path_inside_the_project(self):
        # C-128: absolute, parent, backslash and unnormalized paths are refused.
        for bad in ("/etc/passwd", "../outside.py", "engine/../a.py", "engine\\a.py", "./a.py", "engine//a.py", ""):
            with self.subTest(path=bad), self.assertRaisesRegex(ValueError, "project-relative POSIX path"):
                pareto([{"path":bad,"cyclomatic":1}],metric="cyclomatic",expected_paths=None)
        result=pareto([{"path":"a.py","cyclomatic":1}],metric="cyclomatic",expected_paths=["a.py"])
        self.assertEqual(result["rows"][0]["name"],"a.py")

    def test_named_full_denominator_and_independent_coverage(self):
        rows=[{"path":"engine/a.py","cyclomatic":10,"cognitive":None},
              {"path":"engine/b.py","cyclomatic":15,"cognitive":3},
              {"path":"app/c.py","cyclomatic":5,"cognitive":9}]
        paths=[r["path"] for r in rows]
        result=pareto(rows,metric="cyclomatic",expected_paths=paths)
        self.assertAlmostEqual(result["rows"][0]["cumulative_share"],25/30)
        self.assertEqual(result["rows"][-1]["name"],"app/")
        result=pareto(rows,metric="cognitive",expected_paths=paths)
        self.assertEqual(result["coverage"],"Partial")
        self.assertIsNone(result["rows"][0]["share"])
        self.assertEqual(result["missing"],["engine/a.py"])
        drill=pareto(rows,metric="cyclomatic",expected_paths=paths,folder="engine")
        self.assertEqual(drill["scope_total"],25)
        self.assertEqual(drill["rows"][0]["name"],"engine/b.py")
        self.assertEqual(pareto(rows,metric="cyclomatic",expected_paths=None)["coverage"],"Partial")
        with self.assertRaises(ValueError):
            pareto([dict(rows[0],revision="1"),dict(rows[1],revision="2")],metric="cyclomatic",expected_paths=paths)

    def test_incomplete_cognitive_scan_withholds_only_cognitive_shares(self):
        rows=[{"path":f"f{i}.py","cyclomatic":i+1,"cognitive":None if i in (3,7) else i} for i in range(10)]
        paths=[r["path"] for r in rows]
        cyclomatic=pareto(rows,metric="cyclomatic",expected_paths=paths)
        cognitive=pareto(rows,metric="cognitive",expected_paths=paths)
        self.assertEqual((cyclomatic["coverage"],cyclomatic["measured"],cyclomatic["expected"]),("Complete",10,10))
        self.assertEqual(cyclomatic["scope_total"],55)
        self.assertAlmostEqual(cyclomatic["rows"][0]["share"],10/55)
        self.assertEqual((cognitive["coverage"],cognitive["measured"],cognitive["expected"]),("Partial",8,10))
        self.assertEqual(cognitive["missing"],["f3.py","f7.py"])
        self.assertIsNone(cognitive["scope_total"])
        self.assertEqual({r["share"] for r in cognitive["rows"]},{None})

    def test_findings_count_each_finding_once(self):
        f=[{"id":"a","rule":"alpha"},{"id":"b","rule":"beta"},{"id":"a","rule":"alpha"}]
        self.assertEqual(finding_pareto(f,complete=True)["scope_total"],2)


if __name__=="__main__":
    unittest.main()
