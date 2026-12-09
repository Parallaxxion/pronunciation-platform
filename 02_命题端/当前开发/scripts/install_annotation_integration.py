"""Apply the small annotation extension to an existing management source checkout.

Only app.py and the new admin_annotation_extension.py are touched. The original
app.py is backed up, and a unified diff is printed before the write.
"""
import argparse
import difflib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANCHOR = '    from portal import install\n'
INSERT = ('    from admin_annotation_extension import install as install_annotations\n'
          '    install_annotations(app, store, current, writer)\n\n')


def install(target, apply=False):
    target = Path(target).resolve()
    app = target / 'app.py'
    before = app.read_text(encoding='utf-8')
    if ('install_annotations(app, store, current, writer)' in before or
            'install_workbench(app, store, current, writer)' in before):
        after = before
    else:
        if before.count(ANCHOR) != 1:
            raise ValueError('管理端结构已改变：未找到唯一 portal 安装位置，请人工核对')
        after = before.replace(ANCHOR, INSERT + ANCHOR)
    print(''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                     fromfile=str(app), tofile=str(app))))
    extension = ROOT / 'integration' / 'admin_annotation_extension.py'
    print('新增/更新:', target / extension.name)
    if apply:
        if after != before:
            backup = target / 'app.py.bak_before_annotations'
            if not backup.exists():
                backup.write_bytes(app.read_bytes())
            app.write_text(after, encoding='utf-8')
        (target / extension.name).write_bytes(extension.read_bytes())
        bridge = ROOT / 'integration' / 'annotation_bridge.py'
        (target / bridge.name).write_bytes(bridge.read_bytes())
    return after


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--admin-dir', required=True, type=Path)
    parser.add_argument('--apply', action='store_true', help='默认只显示差异；指定后写入')
    args = parser.parse_args()
    install(args.admin_dir, args.apply)
