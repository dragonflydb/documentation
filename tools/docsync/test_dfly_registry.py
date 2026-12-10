from __future__ import annotations

import textwrap
import unittest

from tools.docsync import dfly_registry


def registrations(source: str) -> dict[str, dfly_registry.Registration]:
    found = list(dfly_registry.iter_registrations(textwrap.dedent(source)))
    by_name = {reg.command: reg for reg in found}
    assert len(by_name) == len(found), "fixture registers a command twice"
    return by_name


class HandlerFormsTests(unittest.TestCase):
    """Every way Dragonfly v2.1.0 and v2.2.0 name a command's handler."""

    def test_handler_is_read_from_each_registration_form(self) -> None:
        regs = registrations(
            """
            void StringFamily::Register(CommandRegistry* registry) {
              *registry
                  << CI{"SORT", CO::JOURNALED, -2, 1, 1}.HFUNC(Sort)
                  << CI{"GET", CO::READONLY | CO::FAST, 2, 1, 1}.SetAsyncHandler(CmdGet)
                  << CI{"BITPOS", CO::CommandOpt::READONLY, -3, 1, 1}.SetHandler(&BitPos)
                  << CI{"OBJECT", CO::READONLY, -2, 2, 2}.SetHandler(&GenericFamily::Object)
                  << CI{"MULTI", CO::NOSCRIPT, 1, 0, 0, acl::kMulti}.MFUNC(Multi)
                  << CI{"SETRANGE", CO::JOURNALED, 4, 1, 1}.HFUNC2(SetRange);
            }
            """,
        )

        self.assertEqual(
            {name: reg.handler for name, reg in regs.items()},
            {"SORT": "Sort", "GET": "CmdGet", "BITPOS": "BitPos", "OBJECT": "Object",
             "MULTI": "Multi", "SETRANGE": "SetRange"},
        )
        self.assertEqual(regs["SORT"].calls, ("HFUNC",))
        self.assertEqual(regs["GET"].calls, ("SetAsyncHandler",))
        # A direct handler call names the function itself, qualifier included.
        self.assertEqual(regs["GET"].functions, ("CmdGet",))
        self.assertEqual(regs["BITPOS"].functions, ("BitPos",))
        self.assertEqual(regs["OBJECT"].functions, ("GenericFamily::Object",))

    def test_call_after_the_handler_is_not_the_handler(self) -> None:
        regs = registrations(
            """
            *registry << CI{"EVAL", CO::NOSCRIPT | CO::VARIADIC_KEYS, -3, 3, 3, acl::kEval}
                             .MFUNC(Eval)
                             .SetValidator(&EvalValidator)
                      << CI{"EVAL_RO", CO::NOSCRIPT, -3, 3, 3, acl::kEvalRo}.MFUNC(EvalRo);
            """,
        )

        self.assertEqual(regs["EVAL"].handler, "Eval")
        self.assertEqual(regs["EVAL"].calls, ("MFUNC", "SetValidator"))
        self.assertEqual(regs["EVAL_RO"].handler, "EvalRo")

    def test_call_before_the_handler_does_not_hide_it(self) -> None:
        # v2.2.0 search_family.cc. A parser that expected the handler call right
        # after `}` found no handler for these 13 commands.
        regs = registrations(
            """
            *registry
                << CI{"FT.CREATE", kChangeMask, -2, 0, 0}.SetAclCategories(kSearch).HFUNC(FtCreate)
                << CI{"FT.SEARCH", kReadOnlyMask, -3, 0, 0}.SetAclCategories(kQuery).HFUNC(FtSearch)
                << CI{"FT.TAGVALS", kReadOnlyMask, 3, 0, 0, acl::kFtDangerous | acl::READ}
                       .HFUNC(FtTagVals);
            """,
        )

        self.assertEqual(regs["FT.CREATE"].handler, "FtCreate")
        self.assertEqual(regs["FT.CREATE"].calls, ("SetAclCategories", "HFUNC"))
        self.assertEqual(regs["FT.SEARCH"].handler, "FtSearch")
        self.assertEqual(regs["FT.TAGVALS"].handler, "FtTagVals")

    def test_comments_and_line_breaks_inside_a_chain_are_skipped(self) -> None:
        regs = registrations(
            """
            *registry << CI{"FT.INFO", kReadOnlyMask, -2, 0, 0}
                             // ACL: readable by every search user
                             .SetAclCategories(kSearch | acl::Mask(1, 2))  /* then */
                             .
                             HFUNC ( FtInfo )
                      << CI{"FT._LIST", kReadOnlyMask, 1, 0, 0}.HFUNC(FtList);
            """,
        )

        self.assertEqual(regs["FT.INFO"].handler, "FtInfo")
        self.assertEqual(regs["FT._LIST"].handler, "FtList")

    def test_entry_without_a_handler_call_has_no_handler(self) -> None:
        # ACL-only subcommand entries: the container command (CLIENT) runs them.
        regs = registrations(
            """
            *registry << CI{"CLIENT", CO::NOSCRIPT | CO::LOADING, -2, 0, 0, acl::kClient}.HFUNC(Client)
                      << CI{"CLIENT KILL", CO::HIDDEN, -1, 0, 0, acl::kClientAdmin}
                      << CI{"CLIENT LIST", CO::HIDDEN, -1, 0, 0, acl::kClientAdmin}
                      << CI{"DFLY", CO::ADMIN | CO::HIDDEN, -2, 0, 0, acl::kDfly}.HFUNC(Dfly);
            """,
        )

        self.assertIsNone(regs["CLIENT KILL"].handler)
        self.assertEqual(regs["CLIENT KILL"].functions, ())
        self.assertEqual(regs["CLIENT KILL"].calls, ())
        self.assertTrue(regs["CLIENT KILL"].hidden)
        self.assertIsNone(regs["CLIENT LIST"].handler)
        # The next entry's handler is not borrowed.
        self.assertEqual(regs["CLIENT"].handler, "Client")
        self.assertFalse(regs["CLIENT"].hidden)
        self.assertEqual(regs["DFLY"].handler, "Dfly")
        self.assertTrue(regs["DFLY"].hidden)

    def test_unknown_handler_call_is_reported_as_no_handler(self) -> None:
        # A future registration form must surface as "no handler", never as the
        # handler of a neighbouring call.
        regs = registrations(
            """
            *registry << CI{"NEWCMD", CO::FAST, 2, 1, 1}.SetCoroutine(&NewCmd).SetValidator(&Check)
                      << CI{"LAMBDA", CO::FAST, 1, 0, 0}.SetHandler([](CmdArgList args) { Run(args); });
            """,
        )

        self.assertIsNone(regs["NEWCMD"].handler)
        self.assertEqual(regs["NEWCMD"].functions, ())
        self.assertEqual(regs["NEWCMD"].calls, ("SetCoroutine", "SetValidator"))
        self.assertIsNone(regs["LAMBDA"].handler)
        self.assertEqual(regs["LAMBDA"].functions, ())
        self.assertEqual(regs["LAMBDA"].calls, ("SetHandler",))

    def test_body_and_span_cover_the_whole_registration(self) -> None:
        text = ('x << CI{"SET", CO::JOURNALED | CO::DENYOOM, -3, 1, 1, acl::Mask{1, 2}}'
                ".SetAsyncHandler(CmdSet) << y;")
        [reg] = dfly_registry.iter_registrations(text)

        self.assertEqual(reg.command, "SET")
        # Nested braces do not end the entry early.
        self.assertEqual(reg.body, ", CO::JOURNALED | CO::DENYOOM, -3, 1, 1, acl::Mask{1, 2}")
        self.assertEqual(reg.handler, "CmdSet")
        self.assertEqual(text[reg.start:reg.end],
                         'CI{"SET", CO::JOURNALED | CO::DENYOOM, -3, 1, 1, acl::Mask{1, 2}}'
                         ".SetAsyncHandler(CmdSet)")

    def test_other_braced_initialisers_are_not_registrations(self) -> None:
        text = ('CommandId{"GET", 0};  AclCI{"GET", 0}.HFUNC(Get);  CI{kName, 0}.HFUNC(Get);  '
                'CI{"UNCLOSED", 0')
        self.assertEqual(list(dfly_registry.iter_registrations(text)), [])


class HandlerMacroTests(unittest.TestCase):
    """HFUNC(Rename) names the function the file's `#define HFUNC` says."""

    REGISTRATION = '\nvoid Register(CommandRegistry* registry) {\n' \
                   '  *registry << CI{"RENAME", CO::JOURNALED, 3, 1, 2}.HFUNC(Rename);\n}\n'

    def functions(self, define: str) -> tuple[str, ...]:
        [reg] = dfly_registry.iter_registrations(define + self.REGISTRATION)
        self.assertEqual(reg.handler, "Rename")
        return reg.functions

    def test_macro_definition_decides_the_function(self) -> None:
        cases = {
            "#define HFUNC(x) SetHandler(&Cmd##x)": ("CmdRename",),
            "#define HFUNC(x) SetHandler(&GenericFamily::x)": ("GenericFamily::Rename",),
            "#define HFUNC(x) SetHandler(HandlerFunc(this, &ServerFamily::x))":
                ("ServerFamily::Rename",),
            "#define HFUNC(x) \\\n  SetHandler([this](CmdArgParser parser, CommandContext* cntx) "
            "{ this->x(parser, cntx); })": ("Rename",),
            "#  define HFUNC( name )  SetHandler(&acl :: AclFamily :: name)":
                ("acl::AclFamily::Rename",),
        }
        for define, expected in cases.items():
            with self.subTest(define=define):
                self.assertEqual(self.functions(define), expected)

    def test_without_a_usable_definition_both_spellings_are_candidates(self) -> None:
        for define in ("",                                               # defined elsewhere
                       "#define HFUNC(x) SetHandler(MakeHandler(#x))",   # unknown shape
                       "#define MFUNC(x) SetHandler(&Cmd##x)"):          # another macro
            with self.subTest(define=define):
                self.assertEqual(self.functions(define), ("CmdRename", "Rename"))

    def test_the_definition_in_force_is_the_last_one_above(self) -> None:
        regs = registrations(
            """
            #define HFUNC(x) SetHandler(&Service::x)
            #define MFUNC(x) \\
              SetHandler([this](CmdArgParser parser, CommandContext* cntx) { this->x(parser, cntx); })

            void Service::Register(CommandRegistry* registry) {
              *registry << CI{"QUIT", CO::FAST, 1, 0, 0}.HFUNC(Quit)
                        << CI{"EVAL", CO::NOSCRIPT, -3, 3, 3}.MFUNC(Eval).SetValidator(&EvalValidator);
            }

            #undef HFUNC
            #define HFUNC(x) SetHandler(&Cmd##x)

            void RegisterMore(CommandRegistry* registry) {
              *registry << CI{"PING", CO::FAST, -1, 0, 0}.HFUNC(Ping);
            }
            """,
        )

        self.assertEqual(regs["QUIT"].functions, ("Service::Quit",))
        self.assertEqual(regs["EVAL"].functions, ("Eval",))
        self.assertEqual(regs["PING"].functions, ("CmdPing",))

    def test_definition_below_the_registration_is_not_in_force(self) -> None:
        text = 'x << CI{"PING", 0}.HFUNC(Ping);\n#define HFUNC(x) SetHandler(&Cmd##x)\n'
        [reg] = dfly_registry.iter_registrations(text)
        self.assertEqual(reg.functions, ("CmdPing", "Ping"))


class FindDefinitionTests(unittest.TestCase):
    def definition(self, source: str, fn: str) -> str | None:
        text = textwrap.dedent(source)
        span = dfly_registry.find_definition(text, fn)
        return text[span[0]:span[1]] if span else None

    def test_qualified_name_picks_the_class(self) -> None:
        # generic_family.cc defines Renamer::Rename above the RENAME handler.
        source = """
            ErrorReply Renamer::Rename(bool destination_should_not_exist) {
              return FetchData();
            }

            void GenericFamily::Rename(CmdArgParser parser, CommandContext* cmd_cntx) {
              cmd_cntx->SendError(RenameGeneric(parser));
            }
        """
        self.assertEqual(
            self.definition(source, "GenericFamily::Rename"),
            "void GenericFamily::Rename(CmdArgParser parser, CommandContext* cmd_cntx) {\n"
            "  cmd_cntx->SendError(RenameGeneric(parser));\n}",
        )
        # Unqualified: the first member of that name, as before.
        self.assertIn("FetchData", self.definition(source, "Rename"))
        self.assertIsNone(self.definition(source, "ServerFamily::Rename"))
        self.assertIsNone(self.definition(source, "Renam"))

    def test_outer_qualifiers_of_a_qualified_name_are_allowed(self) -> None:
        source = """
            GenericError ScriptMgr::ScriptParams::ApplyFlags(string_view config, ScriptParams* params) {
              return {};
            }
        """
        self.assertIsNotNone(self.definition(source, "ScriptParams::ApplyFlags"))
        self.assertIsNotNone(self.definition(source, "ScriptMgr::ScriptParams::ApplyFlags"))
        self.assertIsNone(self.definition(source, "Params::ApplyFlags"))

    def test_calls_and_comments_are_not_definitions(self) -> None:
        # Lines that the previous finder took for the definition of the function
        # they call, in v2.1.0 and v2.2.0.
        source = """
            void DispatchTracker::Run() {
              // Almost 1-1 with Wait() above. {
              if (!tracker.Wait(kDispatchTimeout)) {
                LOG(WARNING) << "Couldn't wait for commands to finish dispatching";
              }
              for (auto& entry : server_family->Wait()) {
              }
              shard_set->pool()->Wait([pause_state](unsigned, util::ProactorBase*) {
              });
              auto cb = [&, id = Wait(key, 1)](Transaction* t) {
              };
              return absl::Wait(keys, " ", [](string* out, const GlobType& glob) {
              });
            }

            Replica::Replica(string host)
                : host_(Wait(host)) {
            }
        """
        for fn in ("Wait", "absl::Wait", "tracker.Wait"):
            with self.subTest(fn=fn):
                self.assertIsNone(self.definition(source, fn))
        self.assertTrue(self.definition(source, "DispatchTracker::Run").startswith(
            "void DispatchTracker::Run() {"))

    def test_definition_shapes(self) -> None:
        cases = {
            "void CmdGet(CmdArgList args, CommandContext* cmd_cntx) {\n}": "CmdGet",
            "static OpResult<vector<pair<string, double>>> OpScan(const OpArgs& op_args) {\n}":
                "OpScan",
            "const char* ObjTypeName(int type) {\n}": "ObjTypeName",
            "string& Mutable(string& s) {\n}": "Mutable",
            "template <typename T>\nstd::optional<T> ParseWithDecoder(std::string_view input) {\n}":
                "ParseWithDecoder",
            "template <class P = int64_t> consteval auto ExpiryOneOf() {\n}": "ExpiryOneOf",
            "template <typename F> decltype(auto) VisitRef(F f) const {\n}": "VisitRef",
            "[[nodiscard]] bool LoadScript(string_view sha, ScriptMgr* script_mgr) {\n}":
                "LoadScript",
            "auto First(Parser* parser) -> Result {\n}": "First",
            "void ParseCount(Parser* parser, string_view error = {}) {\n}": "ParseCount",
            "OpResult<uint32_t>\nOpStore(const OpArgs& op_args,\n        string_view key) {\n}":
                "OpStore",
            "  bool IsValid() const noexcept override {\n  }": "IsValid",
        }
        for text, fn in cases.items():
            with self.subTest(fn=fn):
                span = dfly_registry.find_definition("int before;\n\n" + text + "\n\nint after;\n", fn)
                self.assertIsNotNone(span)
                found = ("int before;\n\n" + text + "\n\nint after;\n")[span[0]:span[1]]
                self.assertEqual(found.strip(), text.strip())

    def test_declaration_is_skipped_for_the_definition(self) -> None:
        source = """
            void Flush(Context* cntx);

            void Flush(Context* cntx) {
              cntx->Flush();
            }
        """
        self.assertEqual(self.definition(source, "Flush"),
                         "void Flush(Context* cntx) {\n  cntx->Flush();\n}")


class FindMatchingTests(unittest.TestCase):
    def match(self, text: str, open_ch: str = "{", close_ch: str = "}") -> str:
        start = text.index(open_ch)
        end = dfly_registry.find_matching(text, start, open_ch, close_ch)
        self.assertGreaterEqual(end, 0, text)
        return text[start:end + 1]

    def test_nested_pairs(self) -> None:
        self.assertEqual(self.match("f() { if (x) { y(); } } g() {}"), "{ if (x) { y(); } }")
        self.assertEqual(self.match("call(a, (b), c) + (d)", "(", ")"), "(a, (b), c)")

    def test_closers_in_strings_chars_and_comments_do_not_count(self) -> None:
        self.assertEqual(self.match('{ s = "}"; c = \'}\'; } tail }'), '{ s = "}"; c = \'}\'; }')
        self.assertEqual(self.match("{ // }\n /* } */ x; } tail }"), "{ // }\n /* } */ x; }")
        self.assertEqual(self.match(r'{ s = "\"}"; } tail }'), r'{ s = "\"}"; }')

    def test_apostrophe_between_digits_is_a_digit_separator(self) -> None:
        self.assertEqual(self.match("{ n = 100'000; } tail }"), "{ n = 100'000; }")

    def test_unbalanced_text_has_no_match(self) -> None:
        self.assertEqual(dfly_registry.find_matching("{ never closed", 0), -1)
        self.assertEqual(dfly_registry.find_matching('{ "} in a string"', 0), -1)


if __name__ == "__main__":
    unittest.main()
