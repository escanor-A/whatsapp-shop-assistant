import json
import os
import tempfile
import threading
import unittest
import http.client

import shop_assistant as shop


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.con = shop.connect(self.tmp.name)
        shop.set_shop(self.con, "كشري التحرير", hours="من ١٠ لـ ١٢", address="الفيوم، شارع أحمد عرابي",
                      delivery_fee="10")
        shop.add_product(self.con, "كشري وسط", "45", aliases="كشري,وسط")
        shop.add_product(self.con, "كشري كبير", "60", aliases="كبير")
        shop.add_product(self.con, "رز بلبن", "20", aliases="رز")
        shop.add_product(self.con, "مكرونة بالبشاميل", "55", aliases="مكرونة")

    def tearDown(self):
        self.con.close()
        os.unlink(self.tmp.name)

    def say(self, text, phone="01011112222"):
        return shop.handle(self.con, phone, text)


class NormalizeTests(unittest.TestCase):
    def test_digits(self):
        self.assertEqual(shop.normalize("٢ كشري"), "2 كشري")

    def test_letters_fold(self):
        self.assertEqual(shop.normalize("كشرى"), shop.normalize("كشري"))
        self.assertEqual(shop.normalize("مكرونة"), shop.normalize("مكرونه"))

    def test_definite_article(self):
        self.assertEqual(shop.normalize("الكشري"), "كشري")
        self.assertEqual(shop.normalize("المنيو"), "منيو")

    def test_diacritics_and_punctuation(self):
        self.assertEqual(shop.normalize("كِشري!!"), "كشري")

    def test_quantity_digits_and_words(self):
        self.assertEqual(shop.parse_qty("عايز ٢ كشري"), 2)
        self.assertEqual(shop.parse_qty("عايز كشري"), None)
        self.assertEqual(shop.parse_qty("عايز تلاته كشري"), 3)
        self.assertEqual(shop.parse_qty("٥ رز"), 5)

    def test_money(self):
        self.assertEqual(shop.parse_money("45"), 4500)
        self.assertEqual(shop.parse_money("45.50"), 4550)
        self.assertEqual(shop.format_money(4550), "45.50")
        with self.assertRaises(shop.ShopError):
            shop.parse_money("abc")


class IntentTests(unittest.TestCase):
    def test_each_intent(self):
        cases = {
            "السلام عليكم": "greeting",
            "عندك ايه؟": "menu",
            "بكام الكشري؟": "price",
            "عايز ٢ كشري": "order",
            "طلبي فين": "status",
            "الغي الطلب": "cancel",
            "فاتحين لحد امتى": "hours",
            "فين مكانكم": "place",
            "عايز حد يكلمني": "human",
            "شكرا": "thanks",
            "ايوه": "yes",
            "لا": "no",
            "بتبيعوا بيتزا": "unknown",
        }
        for text, expected in cases.items():
            self.assertEqual(shop.detect_intent(text), expected, text)

    def test_cancel_beats_status(self):
        self.assertEqual(shop.detect_intent("الغي الطلب بتاعي، طلبي فين"), "cancel")


class MatchingTests(Base):
    def test_alias_and_article(self):
        self.assertEqual(shop.extract_items(self.con, "عايز كشري")[0][0].name, "كشري وسط")

    def test_the_longer_name_wins(self):
        items = shop.extract_items(self.con, "بكام الكشري الكبير؟")
        self.assertEqual([product.name for product, _ in items], ["كشري كبير"])

    def test_two_items_in_one_message(self):
        items = shop.extract_items(self.con, "عايز ٢ كشري وسط وكمان رز بلبن")
        self.assertEqual([(p.name, q) for p, q in items], [("كشري وسط", 2), ("رز بلبن", 1)])

    def test_no_match_is_empty(self):
        self.assertEqual(shop.extract_items(self.con, "بيتزا"), [])


class ConversationTests(Base):
    def test_greeting_names_the_shop(self):
        self.assertIn("كشري التحرير", self.say("السلام عليكم").text)

    def test_menu_lists_prices(self):
        text = self.say("عندك ايه").text
        self.assertIn("كشري وسط — 45.00", text)
        self.assertIn("التوصيل: 10.00", text)

    def test_price_question_is_answered_for_that_dish(self):
        self.assertIn("60.00", self.say("بكام الكشري الكبير؟").text)

    def test_hours_and_place(self):
        self.assertIn("١٠", self.say("فاتحين امتى").text)
        self.assertIn("الفيوم", self.say("فين مكانكم").text)

    def test_order_then_confirm_then_address_creates_the_order(self):
        first = self.say("عايز ٢ كشري وسط")
        self.assertIn("أأكد", first.text)
        second = self.say("ايوه")
        self.assertIn("العنوان", second.text)
        third = self.say("شارع المستشفى، عمارة ٧")
        self.assertTrue(third.order_code)
        row = self.con.execute("SELECT * FROM orders WHERE code = ?", (third.order_code,)).fetchone()
        self.assertEqual(row["total_piasters"], 10000)  # 2 × 45 + 10 delivery
        self.assertEqual(row["status"], "new")

    def test_two_dishes_in_one_order(self):
        self.say("عايز ٢ كشري وسط وكمان رز بلبن")
        reply = self.say("ايوه")
        self.say("الفيوم")
        row = self.con.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["items_total_piasters"], 11000)

    def test_status_after_ordering(self):
        self.say("عايز كشري كبير")
        self.say("ايوه")
        reply = self.say("الفيوم، شارع ٧")
        code = reply.order_code
        self.assertIn(code, self.say("طلبي فين؟").text)

    def test_cancel_an_open_order(self):
        self.say("عايز كشري كبير")
        self.say("ايوه")
        self.say("الفيوم")
        reply = self.say("الغي الطلب")
        self.assertIn("ألغيت", reply.text)
        row = self.con.execute("SELECT status FROM orders ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["status"], "cancelled")

    def test_two_misses_hand_the_customer_to_a_human(self):
        self.say("حاجة غريبة خالص")
        reply = self.say("حاجة تانية غريبة")
        self.assertTrue(reply.handoff)
        self.assertIn("حد من الفريق", reply.text)

    def test_handoff_keeps_answering_status(self):
        self.say("كلام مش مفهوم")
        self.say("كلام مش مفهوم تاني")
        reply = self.say("طلبي فين")
        self.assertIn("مفيش أوردر", reply.text)

    def test_messages_are_logged(self):
        self.say("السلام عليكم")
        rows = self.con.execute("SELECT direction, intent FROM messages").fetchall()
        self.assertEqual(rows[0]["direction"], "in")
        self.assertEqual(rows[-1]["direction"], "out")

    def test_empty_message_does_not_crash(self):
        self.assertTrue(self.say("").text)


class CloudPayloadTests(Base):
    def test_reads_a_text_message(self):
        payload = {"entry": [{"changes": [{"value": {"messages": [
            {"from": "201011112222", "type": "text", "text": {"body": "المنيو"}}]}}]}]}
        self.assertEqual(shop.read_cloud_message(payload), ("201011112222", "المنيو"))

    def test_ignores_status_callbacks(self):
        payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x"}]}}]}]}
        self.assertIsNone(shop.read_cloud_message(payload))

    def test_ignores_non_text(self):
        payload = {"entry": [{"changes": [{"value": {"messages": [
            {"from": "2010", "type": "image", "image": {"id": "1"}}]}}]}]}
        self.assertIsNone(shop.read_cloud_message(payload))


class WebhookTests(Base):
    def setUp(self):
        super().setUp()
        self.server = shop.make_server(self.tmp.name, port=0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def post(self, payload):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps(payload).encode("utf-8")
        connection.request("POST", "/webhook", body=body,
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        data = json.loads(response.read().decode("utf-8"))
        connection.close()
        return response.status, data

    def test_a_message_gets_a_reply(self):
        status, data = self.post({"entry": [{"changes": [{"value": {"messages": [
            {"from": "01011112222", "type": "text", "text": {"body": "عندك ايه"}}]}}]}]})
        self.assertEqual(status, 200)
        self.assertIn("كشري", data["replies"][0]["text"])
        self.assertEqual(data["intent"], "menu")

    def test_a_status_callback_is_acknowledged_and_ignored(self):
        status, data = self.post({"entry": [{"changes": [{"value": {"statuses": [{"id": "x"}]}}]}]})
        self.assertEqual(status, 200)
        self.assertEqual(data["replies"], [])

    def test_bad_json_is_a_400(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request("POST", "/webhook", body=b"not json",
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        connection.close()

    def test_health(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request("GET", "/health")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        response.read()
        connection.close()


class CliTests(Base):
    def setUp(self):
        super().setUp()
        self.con.close()
        self.db = self.tmp.name

    def run_cli(self, *argv):
        import contextlib
        import io
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = shop.main(["--db", self.db] + list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_say_prints_the_reply(self):
        code, out, _ = self.run_cli("say", "--phone", "01011112222", "--text", "المنيو")
        self.assertEqual(code, 0)
        self.assertIn("كشري وسط", out)

    def test_unknown_command_error_is_exit_2(self):
        code, _, err = self.run_cli("orders", "status", "--code", "ZZZZ", "--set", "done")
        self.assertEqual(code, 2)
        self.assertIn("no order with code", err)

    def test_demo_runs(self):
        out_dir = os.path.join(os.path.dirname(self.db), "demo")
        code, out, _ = self.run_cli("demo", "--out", out_dir)
        self.assertEqual(code, 0)
        self.assertIn("order", out.lower())


if __name__ == "__main__":
    unittest.main()
