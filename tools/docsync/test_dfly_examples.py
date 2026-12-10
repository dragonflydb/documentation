"""Tests of dfly_examples.py. The replies are real redis-cli output of
Dragonfly v2.2.0; the page outputs are the cases the v2.2.0 docs sync met."""

import unittest

from tools.docsync import dfly_examples
from tools.docsync.dfly_examples import (
    block_examples, command_without_comment, compare, fenced_blocks, random_reply,
    reply_elements, unordered_reply,
)


def lines(text: str) -> list[str]:
    return text.strip("\n").split("\n")


class FencedBlockTests(unittest.TestCase):
    PAGE = (
        "# Title\n\n"
        "```shell\ndragonfly> PING\nPONG\n```\n\n"
        "- A list item:\n\n"
        "  ```bash\n  dragonfly> GET k\n  (nil)\n\n  dragonfly> DEL k\n  ```\n\n"
        "``` bash\ndragonfly> FT._LIST\n```\n\n"
        "```\nplain\n```\n"
    )

    def test_blocks_of_any_info_string_and_indentation(self):
        blocks = fenced_blocks(self.PAGE)
        self.assertEqual([b.info for b in blocks], ["shell", "bash", "bash", ""])
        self.assertEqual([b.indent for b in blocks], ["", "  ", "", ""])
        self.assertEqual([b.line for b in blocks], [3, 10, 17, 21])
        self.assertEqual(blocks[0].body, ("dragonfly> PING", "PONG"))
        # The body of an indented block comes without the indentation.
        self.assertEqual(blocks[1].body, ("dragonfly> GET k", "(nil)", "", "dragonfly> DEL k"))
        self.assertEqual(blocks[2].opening, "``` bash")

    def test_offsets_cover_the_block_as_written(self):
        for block in fenced_blocks(self.PAGE):
            written = self.PAGE[block.start:block.end]
            self.assertTrue(written.startswith(block.opening))
            self.assertTrue(written.endswith(block.closing))
            self.assertEqual(block.render(list(block.body)), written)

    def test_render_keeps_fences_and_indentation(self):
        block = fenced_blocks(self.PAGE)[1]
        self.assertEqual(block.render(["dragonfly> GET k", "", '"v"']),
                         '  ```bash\n  dragonfly> GET k\n\n  "v"\n  ```')

    def test_a_fence_that_is_never_closed_is_no_block(self):
        self.assertEqual(fenced_blocks("text\n```shell\ndragonfly> PING\n"), [])

    def test_a_longer_fence_holds_shorter_ones(self):
        blocks = fenced_blocks("````markdown\n```shell\ndragonfly> PING\n```\n````\n")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].body, ("```shell", "dragonfly> PING", "```"))

    def test_inline_code_is_no_fence(self):
        self.assertEqual(fenced_blocks("Use ```PING``` here.\n```shell\ndragonfly> PING\n```\n")[0].line, 2)


class ExampleTests(unittest.TestCase):
    def test_block_examples(self):
        preamble, examples = block_examples([
            "# Set a key.", "dragonfly> SET k v", "OK", "", "dragonfly> GET k  # read it",
            '"v"', "dragonfly> DEL k"])
        self.assertEqual(preamble, ["# Set a key."])
        self.assertEqual([e.command for e in examples], ["SET k v", "GET k  # read it", "DEL k"])
        self.assertEqual([e.output for e in examples], [("OK", ""), ('"v"',), ()])
        self.assertEqual([e.index for e in examples], [1, 4, 6])

    def test_a_block_without_prompts_has_no_examples(self):
        self.assertEqual(block_examples(["$ redis-cli PING", "PONG"]),
                         (["$ redis-cli PING", "PONG"], []))

    def test_command_without_comment(self):
        for command, expected in [
            ('SET key_expiring "temp_value" EX 1  # Expires in 1 second',
             'SET key_expiring "temp_value" EX 1'),
            ("GET k #", "GET k"),
            ('SET k "a # b"', 'SET k "a # b"'),
            ("SET k 'a # b'", "SET k 'a # b'"),
            ('SET k "a \\" # b"', 'SET k "a \\" # b"'),
            ("PUBLISH ch #1", "PUBLISH ch #1"),
            ("SET k v#1", "SET k v#1"),
            ("PING", "PING"),
            # `GET #` of SORT is the element itself, not a comment.
            ("SORT mylist BY weight_* GET # GET object_*",
             "SORT mylist BY weight_* GET # GET object_*"),
            ("sort_ro mylist get #", "sort_ro mylist get #"),
            ("SORT mylist GET #  # the elements", "SORT mylist GET #"),
            ("SORT mylist LIMIT 0 5  # the first five", "SORT mylist LIMIT 0 5"),
            ("SORT GET  # a key named GET", "SORT GET"),
            ("HGET h GET # a field named GET", "HGET h GET"),
        ]:
            with self.subTest(command=command):
                self.assertEqual(command_without_comment(command), expected)


class ReplyElementsTests(unittest.TestCase):
    def test_nested_arrays(self):
        reply = lines('''
1) 1) "1796853367240-0"
   2) 1) "f"
      2) "v"
2) 1) "1796853367240-1"
   2) 1) "f"
      2) "w"
''')
        self.assertEqual(reply_elements(reply), [
            (("1)", "1)"), ("s", "1796853367240-0")),
            (("1)", "2)", "1)"), ("s", "f")),
            (("1)", "2)", "2)"), ("s", "v")),
            (("2)", "1)"), ("s", "1796853367240-1")),
            (("2)", "2)", "1)"), ("s", "f")),
            (("2)", "2)", "2)"), ("s", "w")),
        ])

    def test_index_padding_does_not_matter(self):
        padded = [f"{n:>2}) \"{chr(96 + n)}\"" for n in range(1, 11)]
        unpadded = [f"{n}) \"{chr(96 + n)}\"" for n in range(1, 11)]
        self.assertEqual(padded[0], ' 1) "a"')
        self.assertEqual(reply_elements(padded), reply_elements(unpadded))
        self.assertEqual(reply_elements(padded)[9], (("10)",), ("s", "j")))

    def test_padded_nested_arrays(self):
        padded = [' 1) 1) "a"', '    2) "b"'] + [f"{n:>2}) (nil)" for n in range(2, 10)] + [
            '10) 1) "x"', '    2) "y"']
        elements = reply_elements(padded)
        self.assertEqual(elements[0], (("1)", "1)"), ("s", "a")))
        self.assertEqual(elements[1], (("1)", "2)"), ("s", "b")))
        self.assertEqual(elements[-1], (("10)", "2)"), ("s", "y")))

    def test_resp3_map(self):
        reply = lines('''
1# "server" => "redis"
2# "proto" => (integer) 3
3# "modules" => (empty array)
''')
        self.assertEqual(reply_elements(reply), [
            (("1#", "key"), ("s", "server")), (("1#",), ("s", "redis")),
            (("2#", "key"), ("s", "proto")), (("2#",), ("i", 3)),
            (("3#", "key"), ("s", "modules")), (("3#",), ("empty", "array")),
        ])

    def test_resp3_map_with_nested_values(self):
        # redis-cli puts the second element of a map value under the map key.
        xinfo = lines('''
 8# "groups" => (integer) 0
 9# "first-entry" => 1) "1796853367240-0"
    2) 1) "f"
       2) "v"
10# "last-entry" => 1) "1796853367240-1"
    2) 1) "f"
       2) "w"
''')
        self.assertEqual(reply_elements(xinfo), [
            (("8#", "key"), ("s", "groups")), (("8#",), ("i", 0)),
            (("9#", "key"), ("s", "first-entry")), (("9#", "1)"), ("s", "1796853367240-0")),
            (("9#", "2)", "1)"), ("s", "f")), (("9#", "2)", "2)"), ("s", "v")),
            (("10#", "key"), ("s", "last-entry")), (("10#", "1)"), ("s", "1796853367240-1")),
            (("10#", "2)", "1)"), ("s", "f")), (("10#", "2)", "2)"), ("s", "w")),
        ])
        tracking = lines('''
1# "flags" => 1~ "on"
   2~ "optin"
2# "redirect" => (integer) 0
''')
        self.assertEqual([path for path, _v in reply_elements(tracking)],
                         [("1#", "key"), ("1#", "1~"), ("1#", "2~"), ("2#", "key"), ("2#",)])

    def test_values(self):
        for text, key in [
            ("(nil)", ("nil",)), ("(integer) -7", ("i", -7)), ("(double) 1", ("d", 1.0)),
            ("(true)", ("b", True)), ("(empty array)", ("empty", "array")),
            ("(empty list or set)", ("empty", "array")),
            ('"PONG"', ("s", "PONG")), ("PONG", ("s", "PONG")),
            ('"\\xff\\n"', ("s", "\xff\n")), ('"\\xFF\\n"', ("s", "\xff\n")),
            ('"13.361389338970184"', ("f", 13.361389338970184)),
            ('"13.36138933897018433"', ("f", 13.361389338970184)),
            ('"10"', ("s", "10")),
            ("(error) ERR syntax error", ("e", "ERR syntax error")),
        ]:
            with self.subTest(text=text):
                self.assertEqual(dfly_examples.value_key(text), key)

    def test_unreadable_layout(self):
        # Elements of one array indented differently; a reply after a reply.
        self.assertIsNone(reply_elements(['1) "a"', '    2) "b"']))
        self.assertIsNone(reply_elements(["(integer) 1", '1) "a"']))
        self.assertIsNone(reply_elements(['1) "a"', '   "wrapped text"']))


class CompareTests(unittest.TestCase):
    def check(self, page, reply, expected, command="", other=None, random=False):
        got = compare(lines(page) if page else [], lines(reply),
                      command, None if other is None else lines(other), random)
        self.assertEqual(got, expected)
        self.assertEqual(dfly_examples.is_cosmetic(got), expected in dfly_examples.COSMETIC)

    def test_same(self):
        self.check('1) "a"\n2) "b"', '1) "a"\n2) "b"', "same")
        self.check('"hello"\n', '"hello"', "same")  # a blank line before the next prompt

    def test_comment(self):
        self.check('"hello"\n# Wait for more than 2 seconds', '"hello"', "comment")
        self.check("(integer) 8  # Previous TTL remains unchanged.", "(integer) 8", "comment")
        self.check('1) "a"  // first\n2) "b"', '1) "a"\n2) "b"', "comment")
        # A `#` inside a quoted value is the value.
        self.check('"a # b"', '"a"', "mismatch")
        # A line the reply has as well is output, not a comment.
        self.check("# Server\nredis_version:7.4.0", "# Server\nredis_version:7.4.0", "same")

    def test_bare(self):
        self.check("", "OK", "bare")
        self.check("# The key is removed.", "(integer) 1", "bare")
        self.check("", "(error) ERR syntax error", "bare-error")

    def test_format(self):
        self.check('"PONG"', "PONG", "format")
        self.check("OK", '"OK"', "format")
        self.check("(empty list or set)", "(empty array)", "format")
        self.check('"\\xFF\\xF0"', '"\\xff\\xf0"', "format")
        self.check('"\\x55"  # the letter U', '"U"', "format")
        self.check('1) 1) "13.36138933897018433"\n   2) "38.11555639549629859"',
                   '1) 1) "13.361389338970184"\n   2) "38.1155563954963"', "format")
        padded = "\n".join(f"{n:>2}) \"{n}\"" for n in range(1, 11))
        unpadded = "\n".join(f"{n}) \"{n}\"" for n in range(1, 11))
        self.check(unpadded, padded, "format")
        self.check('1) 1) "a"\n2) 1) "b"', '1) 1) "a"\n2) 1) "b"', "same")
        # Other values in the same layout are not a matter of format.
        self.check('"PONG"', "PANG", "mismatch")

    def test_order_of_an_unordered_reply(self):
        self.check('1) "c"\n2) "a"\n3) "b"', '1) "a"\n2) "b"\n3) "c"', "order", "SMEMBERS s")
        self.check('1) "b"\n2) "2"\n3) "a"\n4) "1"', '1) "a"\n2) "1"\n3) "b"\n4) "2"',
                   "order", "HGETALL h")
        self.check('1# "b" => "2"\n2# "a" => "1"', '1# "a" => "1"\n2# "b" => "2"',
                   "order", "HGETALL h")
        self.check('1) "0"\n2) 1) "z"\n   2) "l"', '1) "0"\n2) 1) "l"\n   2) "z"',
                   "order", "SCAN 0")
        self.check('1) 1) "Catania"\n   2) "56.4413"\n2) 1) "Palermo"\n   2) "190.4424"',
                   '1) 1) "Palermo"\n   2) "190.4424"\n2) 1) "Catania"\n   2) "56.4413"',
                   "order", "GEORADIUS g 15 37 200 km WITHDIST")
        self.check('"{\\"b\\":2,\\"a\\":[1,2]}"', '"{\\"a\\":[1,2],\\"b\\":2}"',
                   "format", "JSON.GET j")

    def test_order_matters_where_the_reply_is_ordered(self):
        self.check('1) "c"\n2) "a"\n3) "b"', '1) "a"\n2) "b"\n3) "c"', "mismatch", "LRANGE l 0 -1")
        self.check('1) "b"\n2) "a"', '1) "a"\n2) "b"', "mismatch", "ZRANGE z 0 -1")
        self.check('1) 1) "Catania"\n   2) "56.4413"\n2) 1) "Palermo"\n   2) "190.4424"',
                   '1) 1) "Palermo"\n   2) "190.4424"\n2) 1) "Catania"\n   2) "56.4413"',
                   "mismatch", "GEORADIUS g 15 37 200 km WITHDIST ASC")
        # The pairs of a hash stay together: swapped values are another reply.
        self.check('1) "a"\n2) "y"\n3) "b"\n4) "x"', '1) "a"\n2) "x"\n3) "b"\n4) "y"',
                   "mismatch", "HGETALL h")
        self.check('1) "a"\n2) "2"\n3) "b"\n4) "1"', '1) "a"\n2) "1"\n3) "b"\n4) "2"',
                   "number", "HGETALL h")
        # The cursor of SCAN is not part of the unordered collection.
        self.check('1) "17"\n2) 1) "l"\n   2) "z"', '1) "0"\n2) 1) "l"\n   2) "z"',
                   "number", "SCAN 0")
        # A set with another member is not the same set.
        self.check('1) "a"\n2) "x"', '1) "a"\n2) "b"', "mismatch", "SMEMBERS s")

    def test_unordered_reply(self):
        self.assertEqual(unordered_reply("smembers s"), "set")
        self.assertEqual(unordered_reply("ACL USERS"), "set")
        self.assertEqual(unordered_reply("CONFIG GET maxmemory"), "pairs")
        self.assertEqual(unordered_reply("SSCAN s 0"), "scan")
        self.assertEqual(unordered_reply("JSON.GET j $"), "json")
        self.assertIsNone(unordered_reply("JSON.MGET a b $"))
        self.assertIsNone(unordered_reply("GEOSEARCH g FROMMEMBER a BYRADIUS 1 km DESC"))
        self.assertIsNone(unordered_reply("LRANGE l 0 -1"))
        self.assertIsNone(unordered_reply(""))

    def test_volatile(self):
        # An id of an earlier run: the two server runs differ, the type is the same.
        self.check('"1526919030474-55"', '"1796853367240-0"', "volatile", "XADD st * f v",
                   other='"1796853369911-0"')
        self.check("(integer) 4", "(integer) 17", "volatile", "CLIENT ID", other="(integer) 23")
        # What the two runs agree on has to be what the page shows.
        self.check('1) "1526919030474-55"\n2) 1) "f"\n   2) "v"',
                   '1) "1796853367240-0"\n2) 1) "f"\n   2) "v"', "volatile",
                   other='1) "1796853369911-0"\n2) 1) "f"\n   2) "v"')
        self.check('1) "1526919030474-55"\n2) 1) "f"\n   2) "old"',
                   '1) "1796853367240-0"\n2) 1) "f"\n   2) "v"', "volatile-shape",
                   other='1) "1796853369911-0"\n2) 1) "f"\n   2) "v"')
        # Another layout, or a value of another type where the reply changes.
        self.check('"1526919030474-55"', '1) "1796853367240-0"', "volatile-shape",
                   other='1) "1796853369911-0"')
        self.check('"some-id"', "(integer) 17", "volatile-shape", other="(integer) 23")
        # Without a second run the same page is a difference in digits.
        self.check('"1526919030474-55"', '"1796853367240-0"', "number", "XADD st * f v")

    def test_volatile_text_around_the_digits(self):
        # A line of fields that the two runs give with other digits only: the
        # page has to show the same fields, with digits of its own.
        line = '"id={} addr=127.0.0.1:{} name={} db=0 {}phase=process"'
        self.check(line.format(60, 48370, "", ""), line.format(2, 38082, "", ""), "volatile",
                   "CLIENT INFO", other=line.format(2, 50642, "", ""))
        self.check(line.format(60, 48370, 60, ""), line.format(2, 38082, "", "flags=N "),
                   "volatile-shape", "CLIENT INFO", other=line.format(2, 50642, "", "flags=N "))
        self.check('"__guess__"', '"1796853367240-0"', "volatile-shape", "XADD st * f v",
                   other='"1796853369911-0"')
        # Each line of a reply without indices is compared that way.
        self.check("# Stats\nexpired_keys:0\nkeyspace_hits:1", "# Stats\nexpired_keys:0\nkeyspace_hits:5",
                   "volatile", "INFO stats", other="# Stats\nexpired_keys:0\nkeyspace_hits:6")
        self.check("# Stats\nexpired_keys:0\nhits:1", "# Stats\nexpired_keys:0\nkeyspace_hits:5",
                   "volatile-shape", "INFO stats", other="# Stats\nexpired_keys:0\nkeyspace_hits:6")
        # Hex digits only in both runs (a random password, a hash): the page has
        # to show hex digits, whichever; also when both runs happen to give a digit.
        self.check('"a"', '"3"', "volatile", "ACL GENPASS 3", other='"6"')
        self.check('"69ee5ab3"', '"0412c7d9"', "volatile", "ACL GENPASS 32", other='"0412c8d9"')
        self.check('"__guess__"', '"0412c7d9"', "volatile-shape", "ACL GENPASS 32",
                   other='"77d05f3a"')
        self.check('"1700000000"', '"1796853367"', "volatile", "TIME", other='"1796853370"')
        # The runs differ in more than digits: only the type is compared.
        self.check('"64.11MiB"', '"4.85MiB"', "volatile", "INFO", other='"980KiB"')
        self.check('"gjPcyoMtkb"', '"TrWmzuLqsa"', "volatile", other='"qqPcyoMtkb"')

    def test_random_pick(self):
        # Two runs may pick the same member: that does not make the page wrong.
        self.assertTrue(random_reply("srandmember myset 2"))
        self.assertTrue(random_reply("SPOP myset"))
        self.assertFalse(random_reply("SMEMBERS myset"))
        self.assertFalse(random_reply(""))
        self.check('"two"', '"three"', "mismatch", "ZRANDMEMBER z", other='"three"')
        self.check('"two"', '"three"', "volatile", "ZRANDMEMBER z", other='"three"', random=True)
        self.check('1) "a"\n2) "b"', '1) "c"\n2) "b"', "volatile", "SRANDMEMBER s 2",
                   other='1) "d"\n2) "b"', random=True)
        # A reply that depends on an earlier pick: the remaining members.
        self.check('1) "a"\n2) "b"', '1) "b"\n2) "c"', "volatile", "SMEMBERS s", random=True)
        self.check('"two"', '"two"', "same", "ZRANDMEMBER z", random=True)
        # Another layout or type is still a difference: ZRANDMEMBER without a
        # count replies with the member, not with an array.
        self.check('1) "two"', '"three"', "volatile-shape", "ZRANDMEMBER z", random=True)
        self.check('1) "a"\n2) "b"', '1) "c"', "volatile-shape", "SRANDMEMBER s 2", random=True)
        self.check('"two"', "(integer) 2", "volatile-shape", "ZRANDMEMBER z", random=True)
        self.check('"two"', "(error) ERR syntax error", "error", "ZRANDMEMBER z", random=True)

    def test_number(self):
        self.check("(integer) -3", "(integer) -768", "number", "BITFIELD_RO k GET i8 0")
        self.check("(integer) 8", "(integer) 10", "number", "TTL mykey", other="(integer) 10")
        self.check("(integer) 1", "(integer) 0", "number")

    def test_nodata(self):
        self.check('"hello"', "(nil)", "nodata")
        self.check('1) "a"\n2) "b"', "(empty array)", "nodata")
        self.check("(nil)", "1) (nil)", "nodata", "COMMAND INFO nosuch")

    def test_errors(self):
        self.check("OK", "(error) ERR syntax error", "error")
        self.check("QUEUED", "(error) ERR unknown command `BOGUS`", "error")
        self.check("(error) ERR wrong number of arguments for 'get' command",
                   "(error) ERR wrong number of arguments for 'GET' command", "error-text")
        self.check("(error) ERR syntax error", "(error) ERR syntax error", "same")
        # An error inside an array reply (EXEC) is an error.
        self.check('1) OK\n2) "v"', "1) OK\n2) (error) WRONGTYPE Operation against a key",
                   "error")
        # The page documents an error, the server answers without one.
        self.check("(error) ERR no such key", "OK", "mismatch")

    def test_mismatch(self):
        self.check('"a"', '"b"', "mismatch")
        self.check('1) "a"\n2) "b"', '1) "a"\n2) "b"\n3) "c"', "mismatch")
        self.check('"v"', "", "mismatch")

    def test_severity_names_every_class(self):
        self.assertLessEqual(dfly_examples.COSMETIC, set(dfly_examples.SEVERITY))
        self.assertEqual(len(dfly_examples.RANK), len(dfly_examples.SEVERITY))


if __name__ == "__main__":
    unittest.main()
