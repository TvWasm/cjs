"""Offline tests for the cmg.m3u publishing job."""
import tempfile
import unittest
from pathlib import Path

import update_cmg as cmg


def number(n):
    if n < 128:
        return bytes([n])
    return bytes([128 | (n & 127)]) + number(n >> 7)


def field(tag, data):
    return number(tag * 8 + 2) + number(len(data)) + data


def record(pid, name, group, cnlid, badges=()):
    tags = b"".join(field(16, field(1, field(1, code) + field(2, label.encode())))
                    for code, label in badges)
    return field(15, b"".join(field(i, val.encode()) for i, val in (
        (1, "tv-channel-list"), (2, name), (4, pid), (6, cnlid), (11, group))) + tags)


def directory(*records):
    block = field(2, b"tvChannel") + b"".join(records)
    return b"\x08" + number(200) + field(2, field(2, block))


class UpdateCmgTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "cmg.m3u"
        self.out.write_text("#EXTM3U\n", encoding="utf-8")
        self.backup = (cmg.ROOT / "cctv.m3u").read_text(encoding="utf-8")
        (self.root / "cctv.m3u").write_text(self.backup, encoding="utf-8")
        self.rows = [record(str(600000000 + i), f"CCTV{i + 1}" if i < 40 else f"卫视{i}",
                            "yangshi" if i < 40 else "weishi", str(2000000000 + i))
                     for i in range(65)]

    def test_updates_stream_without_changing_pid_or_backup(self):
        def build(cnlid):
            cmg.refresh(self.root, directory(*self.rows, record("600190402", "云南卫视", "weishi", cnlid)))
            return self.out.read_text(encoding="utf-8")
        old = build("2025561303")
        new = build("2051121303")
        self.assertIn("cmg.cjs?id=600190402&cnlid=2051121303", new)
        self.assertEqual(new, old.replace("2025561303", "2051121303"))
        self.assertIn('tvg-id="CCTV1" group-title="央视频道",CCTV-1 综合', new)
        self.assertEqual(new.count("cmg.cjs?id="), 66)
        for line in self.backup.splitlines():
            if line.startswith(cmg.BASE):
                self.assertEqual(new.splitlines().count(line), 1)
        self.assertLess(new.index("cmg.cjs?id="), new.index("cctv.cjs?id="))
        stamp = self.out.stat().st_mtime_ns
        build("2051121303")
        self.assertEqual(self.out.stat().st_mtime_ns, stamp)

    def test_legacy_routes_follow_their_channel_across_refreshes(self):
        extra = [record(str(610000000 + i), name, "weishi", str(2050000000 + i))
                 for i, name in enumerate(cmg.REGIONAL_PAGES)]
        cmg.refresh(self.root, directory(*self.rows, *extra))
        original = self.out.read_text(encoding="utf-8")
        self.assertLess(original.index("cctv.cjs?id=cctv6\n"), original.index("cmg.cjs?id=600000005&"))
        for i, (name, page) in enumerate(cmg.REGIONAL_PAGES.items()):
            label = f'#EXTINF:-1 group-title="卫视频道",{name}\n'
            self.assertIn(f'{label}{page}\n{label}{cmg.BASE}cmg.cjs?id={610000000+i}&', original)
            self.assertEqual(original.count(page), 1)
        for _ in range(2):
            cmg.refresh(self.root, directory(*self.rows))
            self.assertEqual(original, self.out.read_text(encoding="utf-8"))
        paid = record("610000000", "吉林卫视", "weishi", "2050000000", [(b"30002", "VIP")])
        cmg.refresh(self.root, directory(*self.rows, paid))
        final = self.out.read_text(encoding="utf-8")
        self.assertNotIn(cmg.REGIONAL_PAGES["吉林卫视"], final)
        self.assertNotIn("吉林卫视", final)

    def test_omitted_channels_survive_until_replaced(self):
        def build(*more):
            cmg.refresh(self.root, directory(*self.rows, *more))
            return self.out.read_text(encoding="utf-8")
        original = build(record("600190400", "陕西卫视", "weishi", "2029795103"))
        self.assertEqual(original, build())
        self.assertEqual(original, build())
        changed = build(record("610190400", "陕西卫视", "weishi", "2051219401"))
        self.assertNotIn("id=600190400&", changed)
        self.assertEqual(changed.count("陕西卫视"), 1)
        renamed = build(record("610190400", "新名称", "weishi", "2051219401"))
        self.assertNotIn("陕西卫视", renamed)
        self.assertEqual(renamed.count("id=610190400&"), 1)

    def test_vip_never_restored_by_previous_pid_or_label(self):
        def refresh(pid, name, badges=()):
            extra = record(pid, name, "yangshi", "2026874403", badges)
            cmg.refresh(self.root, directory(*self.rows, extra))
            return self.out.read_text(encoding="utf-8")
        free = [(b"30001", "电视-pid-限免")]
        vip = [(b"30002", "电视-pid-VIP")]
        for pid, name in [("600099637", "新名称"), ("610099637", "世界地理")]:
            self.assertIn("世界地理", refresh("600099637", "世界地理", free))
            result = refresh(pid, name, vip + [(b"30004", "电视-pid-4k")])
            self.assertNotIn("世界地理", result)
            self.assertNotIn("新名称", result)
            self.assertNotIn("id=600099637&", result)
            self.assertEqual(result, refresh(pid, name, vip))
        self.assertIn("世界地理", refresh("600099637", "世界地理", free))

    def test_partial_and_malformed_responses_preserve_previous(self):
        good = directory(*self.rows)
        cmg.refresh(self.root, good)
        saved = self.out.read_bytes()
        for bad in (b"", b"<html>", good[:-1], good[:120], directory(*self.rows[:40]),
                    directory(*(self.rows[:31] + self.rows[40:59])),
                    directory(*self.rows, record("600000001", "conflict", "weishi", "2222222222")),
                    directory(*self.rows, record("600999999", "bad\n#EXTINF", "weishi", "2222222222")),
                    directory(*self.rows, record("600999999", "test", "weishi", "0&x=bad"))):
            with self.assertRaises(ValueError):
                cmg.refresh(self.root, bad)
            self.assertEqual(saved, self.out.read_bytes())


if __name__ == "__main__":
    unittest.main()
