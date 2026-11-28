import contextlib
import io
import os
import re
import unittest

import _util  # noqa: F401


class ApiExampleTest(unittest.TestCase):
    def test_the_example_in_api_md_runs_and_prints_what_the_page_says(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "API.md")) as fh:
            text = fh.read()
        blocks = re.findall(r"```python\n(.*?)```", text, re.S)
        example = blocks[-1]
        self.assertLessEqual(len([line for line in example.splitlines() if line.strip()]), 30)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(compile(example, "API.md example", "exec"), {"__name__": "api_example"})
        printed = out.getvalue().strip()
        self.assertEqual(printed, "CONFIRMED native_resume 1 0 False 0.975")
        self.assertIn("`%s`" % printed, text)
        exec(compile(blocks[0], "API.md imports", "exec"), {})          # the import lines are valid


if __name__ == "__main__":
    unittest.main()
