import base64, json, os, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.SENT = object()
fake_core.need_lab = lambda user: user["lab"]
fake_core.lab_uuid = lambda lab, cookie: lab


class FakeFail(Exception):
    def __init__(self, code, message):
        self.code, self.msg = code, message


fake_core.Fail = FakeFail
with patch.dict(sys.modules, {"core": fake_core}):
    import topomaps


class Topomaps(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = patch.object(topomaps, "ROOT", self.temp.name)
        self.root.start()
        self.addCleanup(self.root.stop)
        self.lab = "12345678-1234-1234-1234-123456789abc"
        self.ctx = types.SimpleNamespace(user={"lab": self.lab, "role": "editor"}, cookie="", q={}, body={})
        self.png = b"\x89PNG\r\n\x1a\nexample"
        self.jpg = b"\xff\xd8\xffexample"

    def create(self, data=None, name="Floor"):
        self.ctx.body = {"name": name, "image": base64.b64encode(data or self.png).decode()}
        return topomaps.create(self.ctx)

    def test_round_trip_and_lab_isolation(self):
        item = self.create()
        areas = [{"x": 10, "y": 20, "w": 30, "h": 40, "node": 3}]
        self.ctx.body = {"id": item["id"], "name": "Renamed", "areas": areas}
        topomaps.save(self.ctx)
        self.assertEqual(topomaps.list_maps(self.ctx)[0]["areas"], [{**areas[0], "shape": "rect", "label": ""}])
        self.assertEqual(topomaps.list_maps(self.ctx)[0]["name"], "Renamed")
        self.ctx.user["lab"] = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        self.assertEqual(topomaps.list_maps(self.ctx), [])
        self.ctx.q = {"id": item["id"]}
        with self.assertRaises(FakeFail):
            topomaps.image(self.ctx)

    def test_png_jpeg_magic_and_size(self):
        self.assertTrue(self.create(self.jpg)["image"].endswith(".jpg"))
        self.assertTrue(self.create(b"\x89PNG\r\n\x1a\n" + b"x" * (8 * 1024 * 1024 - 8))["image"].endswith(".png"))
        for data in (b"not an image", b"\x89PNG\r\n\x1a\n" + b"x" * (8 * 1024 * 1024)):
            with self.subTest(length=len(data)), self.assertRaises(FakeFail):
                self.create(data)
        self.ctx.body = {"name": "bad", "image": "not base64!"}
        with self.assertRaises(FakeFail):
            topomaps.create(self.ctx)

    def test_invalid_area_and_name_rejected(self):
        item = self.create()
        for area in ({"x": -1, "y": 0, "w": 1, "h": 1, "node": 1},
                     {"x": 90, "y": 0, "w": 11, "h": 1, "node": 1},
                     {"x": 0, "y": 0, "w": 1, "h": 1, "node": 0},
                     {"x": float("nan"), "y": 0, "w": 1, "h": 1, "node": 1}):
            self.ctx.body = {"id": item["id"], "name": "Map", "areas": [area]}
            with self.subTest(area=area), self.assertRaises(FakeFail):
                topomaps.save(self.ctx)
        with self.assertRaises(FakeFail):
            self.create(name="  ")

    def test_user_cannot_change(self):
        item = self.create()
        self.ctx.user["role"] = "user"
        self.assertEqual(len(topomaps.list_maps(self.ctx)), 1)
        for route, body in ((topomaps.create, {"name": "x", "image": ""}),
                            (topomaps.save, {"id": item["id"], "name": "x", "areas": []}),
                            (topomaps.delete, {"id": item["id"]})):
            self.ctx.body = body
            with self.subTest(route=route), self.assertRaises(FakeFail) as exc:
                route(self.ctx)
            self.assertEqual(exc.exception.code, 403)

    def test_non_object_request_is_rejected(self):
        self.ctx.body = []
        for route in (topomaps.create, topomaps.save, topomaps.delete):
            with self.subTest(route=route), self.assertRaises(FakeFail) as exc:
                route(self.ctx)
            self.assertEqual(exc.exception.code, 400)

    def test_path_traversal_and_symlink_are_rejected(self):
        item = self.create()
        for bad in ("../outside", "/tmp/file", item["id"] + "/../x"):
            self.ctx.body = {"id": bad}
            with self.subTest(bad=bad), self.assertRaises(FakeFail):
                topomaps.delete(self.ctx)
        self.ctx.user["lab"] = "../../outside"
        with self.assertRaises(FakeFail):
            topomaps.list_maps(self.ctx)
        other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        os.symlink(self.temp.name, os.path.join(self.temp.name, other))
        self.ctx.user["lab"] = other
        with self.assertRaises(FakeFail):
            topomaps.list_maps(self.ctx)

    def test_image_symlink_cannot_be_read_or_deleted(self):
        item = self.create()
        path = os.path.join(self.temp.name, self.lab, item["image"])
        os.unlink(path)
        os.symlink(os.path.join(self.temp.name, "outside"), path)
        self.ctx.q = {"id": item["id"]}
        self.ctx.body = {"id": item["id"]}
        for route in (topomaps.image, topomaps.delete):
            with self.subTest(route=route), self.assertRaises(FakeFail):
                route(self.ctx)
        self.assertEqual(len(topomaps.list_maps(self.ctx)), 1)

    def test_delete_removes_map_and_image(self):
        item = self.create()
        self.ctx.body = {"id": item["id"]}
        topomaps.delete(self.ctx)
        self.assertEqual(topomaps.list_maps(self.ctx), [])
        self.assertFalse(os.path.exists(os.path.join(self.temp.name, self.lab, item["image"])))

    def test_delete_missing_image_removes_metadata(self):
        item = self.create()
        os.unlink(os.path.join(self.temp.name, self.lab, item["image"]))
        self.ctx.body = {"id": item["id"]}
        self.assertEqual(topomaps.delete(self.ctx), {"deleted": item["id"]})
        self.assertEqual(topomaps.list_maps(self.ctx), [])

    def test_invalid_metadata_reports_controlled_server_error(self):
        self.create()
        path = os.path.join(self.temp.name, self.lab, "maps.json")
        for contents in ('{}', '{'):
            with self.subTest(contents=contents):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(contents)
                with self.assertRaises(FakeFail) as exc:
                    topomaps.list_maps(self.ctx)
                self.assertEqual(exc.exception.code, 500)
                self.assertEqual(exc.exception.msg, "invalid maps metadata")
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(f.read(), contents)

    def test_image_response_and_content_type_for_user(self):
        item = self.create(self.jpg)
        responses = []
        self.ctx.user["role"] = "user"
        self.ctx.q = {"id": item["id"]}
        self.ctx.handler = types.SimpleNamespace(reply=lambda *a, **kw: responses.append((a, kw)))
        self.assertIs(topomaps.image(self.ctx), fake_core.SENT)
        self.assertEqual(responses[0][1]["raw"], self.jpg)
        self.assertEqual(responses[0][1]["ctype"], "image/jpeg")


    def test_shapes_labels_and_links(self):
        item = self.create()
        areas = [{"x": 5, "y": 5, "w": 20, "h": 10, "node": 1, "shape": "ellipse", "label": " Core "}]
        links = [{"points": [[10, 10], [50, 50], [90, 10]], "net": 2}]
        self.ctx.body = {"id": item["id"], "name": "D", "areas": areas, "links": links}
        saved = topomaps.save(self.ctx)
        self.assertEqual(saved["areas"][0]["shape"], "ellipse")
        self.assertEqual(saved["areas"][0]["label"], "Core")
        self.assertEqual(saved["links"], [{"points": [[10.0, 10.0], [50.0, 50.0], [90.0, 10.0]], "net": 2}])
        bad = [
            {"areas": [{**areas[0], "shape": "star"}], "links": []},
            {"areas": [{**areas[0], "label": "x" * 41}], "links": []},
            {"areas": [], "links": [{"points": [[1, 1]], "net": 2}]},
            {"areas": [], "links": [{"points": [[1, 1], [200, 1]], "net": 2}]},
            {"areas": [], "links": [{"points": [[1, 1], [2, 2]], "net": 0}]},
        ]
        for body in bad:
            self.ctx.body = {"id": item["id"], "name": "D", **body}
            with self.assertRaises(topomaps.core.Fail):
                topomaps.save(self.ctx)


if __name__ == "__main__":
    unittest.main()
