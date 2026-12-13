"""Summary refresh must not approve or close human review issues."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('stamp_review.py')


class StampTests(unittest.TestCase):
    def run_stamp(self, issues, dry=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); bank = root/'bank.json'; review = root/'review.json'
            bank.write_text('{"items":[]}', encoding='utf-8')
            value = {'status':'pass', 'issues':issues, 'p0_open':0, 'p1_open':4}
            review.write_text(json.dumps(value), encoding='utf-8')
            before = review.read_bytes()
            args = [sys.executable, str(SCRIPT), '--level','1','--bank',str(bank),'--review',str(review)]
            if dry: args.append('--dry-run')
            subprocess.run(args, check=True, capture_output=True)
            after = json.loads(review.read_text(encoding='utf-8'))
            self.assertEqual(after['issues'], issues)
            self.assertEqual(after['status'], 'pass')
            if dry: self.assertEqual(before,review.read_bytes())
            else:self.assertEqual(after['bank_sha256'],hashlib.sha256(bank.read_bytes()).hexdigest())
            return after

    def test_resolved_counts_become_zero(self):
        result = self.run_stamp([{'id':str(i),'severity':'P1','status':'resolved'} for i in range(4)])
        self.assertEqual(result['p1_open'],0)

    def test_unresolved_issues_are_preserved(self):
        result = self.run_stamp([{'severity':'P0','status':'open'},{'severity':'P1','status':'open'}])
        self.assertEqual((result['p0_open'],result['p1_open']),(1,1))

    def test_dry_run_does_not_write(self):
        self.run_stamp([],dry=True)


if __name__=='__main__':unittest.main(verbosity=2)
