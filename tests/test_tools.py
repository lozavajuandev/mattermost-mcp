"""What each tool sends to Mattermost and what it answers."""

import base64
import os
import tempfile
import unittest

import support
from support import server


class ReadOnlyMode(support.ServerCase):
    def test_read_only_mode_hides_the_write_tools(self):
        names = [t["name"] for t in self.rpc("tools/list", tools=self.tools(read_only=True))["result"]["tools"]]
        self.assertEqual(names, ["whoami", "list_channels", "search_users", "read_messages", "read_thread",
                                 "search_messages"])

    def test_read_only_mode_refuses_the_write_tools(self):
        tools = self.tools(read_only=True)
        for name, arguments in (("send_message", {"channel": "town-square", "message": "hi"}),
                                ("edit_message", {"post_id": support.post_id(1), "message": "hi"}),
                                ("add_reaction", {"post_id": support.post_id(1), "emoji": "thumbsup"})):
            self.assertEqual(self.err(name, arguments, tools), "Error: Unknown or disabled tool: " + name)
        self.assertEqual(self.fake.requests, [])

    def test_read_only_mode_still_reads(self):
        self.assertIn("Hello team", self.ok("read_messages", {"channel": "town-square"}, self.tools(read_only=True)))

    def test_read_only_is_switched_on_by_1_true_or_yes(self):
        listing = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
        for value, read_only in (("1", True), ("true", True), ("YES", True), ("0", False), ("", False), ("no", False)):
            session = support.play_stdio(server, self.fake, {"env": self.env(MATTERMOST_READ_ONLY=value),
                                                             "input": listing})
            names = [t["name"] for t in session["steps"][0]["output"]["result"]["tools"]]
            self.assertEqual("send_message" not in names, read_only, value)


class ChannelReferences(support.ServerCase):
    """The `channel` argument accepts several forms; each must end up in the right channel."""

    def channel_read(self, ref, **kw):
        text = self.ok("read_messages", dict({"channel": ref}, **kw))
        posts = self.sent("GET", "/api/v4/channels/")
        return text, [r["path"].split("/")[4] for r in posts if "/posts" in r["path"]]

    def test_at_username_opens_the_direct_message_with_that_user(self):
        text, read = self.channel_read("@bob")
        self.assertEqual(read, [support.DM_ALICE_BOB])
        self.assertTrue(text.startswith("@bob:"))
        self.assertEqual(self.sent("POST", "/api/v4/channels/direct")[0]["json"], [support.ALICE, support.BOB])

    def test_several_at_usernames_open_a_group_that_includes_me(self):
        text, read = self.channel_read("@bob,@carol")
        self.assertEqual(read, [support.GROUP_ABC])
        self.assertTrue(text.startswith("group alice, bob, carol:"))
        self.assertEqual(self.sent("POST", "/api/v4/channels/group")[0]["json"],
                         sorted([support.ALICE, support.BOB, support.CAROL]))

    def test_plain_name_is_looked_up_in_my_team(self):
        text, read = self.channel_read("town-square")
        self.assertEqual(read, [support.TOWN])
        self.assertTrue(text.startswith("~town-square:"))

    def test_tilde_name_is_the_same_as_the_plain_name(self):
        self.assertEqual(self.channel_read("~town-square")[1], [support.TOWN])

    def test_team_slash_name_looks_in_that_team(self):
        tools = self.tools(token=support.TOKEN_CAROL)
        self.ok("read_messages", {"channel": "second/town-square"}, tools)
        self.ok("read_messages", {"channel": "main/town-square"}, tools)
        read = [r["path"].split("/")[4] for r in self.sent("GET", "/api/v4/channels/")]
        self.assertEqual(read, [support.SECOND_TOWN, support.TOWN])

    def test_display_name_is_matched_ignoring_case(self):
        self.assertEqual(self.channel_read("secret PLANS")[1], [support.SECRET])

    def test_channel_id_is_used_directly(self):
        self.assertEqual(self.channel_read(support.SECRET)[1], [support.SECRET])
        self.assertEqual(self.sent("GET", "/api/v4/teams/"), [])

    def test_a_name_shaped_like_an_id_falls_back_to_the_lookup_by_name(self):
        self.assertEqual(self.channel_read("abcdefghijklmnopqrstuvwxyz")[1], [support.IDLIKE])

    def test_surrounding_spaces_are_ignored(self):
        self.assertEqual(self.channel_read("  town-square ")[1], [support.TOWN])

    def test_unknown_channel_is_a_clear_error(self):
        self.assertEqual(self.err("read_messages", {"channel": "nowhere"}),
                         "Error: Cannot find channel 'nowhere' (or you are not a member)")

    def test_unknown_user_is_a_clear_error(self):
        self.assertEqual(self.err("read_messages", {"channel": "@nobody"}), "Error: User @nobody does not exist")

    def test_empty_channel_is_refused(self):
        self.assertEqual(self.err("read_messages", {"channel": "  "}), "Error: Missing channel")
        self.assertEqual(self.fake.requests, [])

    def test_default_team_is_where_plain_names_are_looked_up(self):
        tools = self.tools(token=support.TOKEN_CAROL, team="second")
        self.ok("read_messages", {"channel": "town-square"}, tools)
        self.assertEqual([r["path"].split("/")[4] for r in self.sent("GET", "/api/v4/channels/")],
                         [support.SECOND_TOWN])

    def test_without_a_default_team_every_team_of_mine_is_searched(self):
        tools = self.tools(token=support.TOKEN_CAROL)
        self.assertTrue(self.ok("read_messages", {"channel": "second-chat"}, tools).startswith("~second-chat:"))

    def test_team_must_be_one_of_my_teams(self):
        self.assertEqual(self.err("read_messages", {"channel": "town-square", "team": "second"}),
                         "Error: You do not belong to team 'second'")

    def test_tools_that_need_one_team_ask_for_it_when_i_have_several(self):
        tools = self.tools(token=support.TOKEN_CAROL)
        self.assertEqual(self.err("list_channels", {}, tools),
                         "Error: You belong to several teams; specify 'team'. Teams: main, second")

    def test_user_without_teams_gets_a_clear_error(self):
        self.assertEqual(self.err("list_channels", {}, self.tools(token=support.TOKEN_ERIN)),
                         "Error: Your user does not belong to any team")


class Reading(support.ServerCase):
    def test_whoami_reports_user_server_and_teams(self):
        self.assertEqual(self.ok("whoami"),
                         "Acting as @alice — Alice Example\nServer: https://chat.example.com\nTeams: Main Team (main)")

    def test_list_channels_shows_every_kind_of_channel_with_its_id(self):
        lines = self.ok("list_channels").split("\n")
        self.assertEqual(lines[0], "Team main:")
        self.assertIn("@bob  [direct]    (id %s)" % support.DM_ALICE_BOB, lines)
        self.assertIn("group alice, bob, carol  [group]  alice, bob, carol  (id %s)" % support.GROUP_ABC, lines)
        self.assertIn("~town-square  [public]  Town Square  (id %s)" % support.TOWN, lines)
        self.assertIn("~secret-plans  [private]  Secret Plans  (id %s)" % support.SECRET, lines)

    def test_list_channels_filter_matches_name_or_display_name_ignoring_case(self):
        self.assertEqual(self.ok("list_channels", {"filter": "SECRET"}).split("\n")[1:],
                         ["~secret-plans  [private]  Secret Plans  (id %s)" % support.SECRET])
        self.assertEqual(self.ok("list_channels", {"filter": "no such thing"}), "Team main:\n(none)")

    def test_search_users_hides_deactivated_users(self):
        text = self.ok("search_users", {"term": "example"})
        self.assertIn("@alice — Alice Example Engineer", text.split("\n"))
        self.assertIn("@bob — Bob Example", text.split("\n"))
        self.assertNotIn("dave", text)
        self.assertEqual(self.sent("POST", "/api/v4/users/search")[0]["json"], {"term": "example", "limit": 20})

    def test_search_users_without_matches_says_so(self):
        self.assertEqual(self.ok("search_users", {"term": "zzz"}), "No results")

    def test_read_messages_lists_oldest_first_with_author_time_and_post_id(self):
        text = self.ok("read_messages", {"channel": "town-square"})
        blocks = text.split("\n\n")
        self.assertEqual(blocks[0], "~town-square:")
        self.assertEqual(blocks[1], "[2026-01-01 12:01 UTC] @alice (post %s):\nHello team" % support.post_id(1))
        self.assertEqual(len(blocks), 6)

    def test_read_messages_marks_thread_replies_and_attachments(self):
        text = self.ok("read_messages", {"channel": "town-square"})
        self.assertIn("@bob (post %s) (reply to %s):\nReply in the thread" % (support.post_id(2), support.post_id(1)),
                      text)
        self.assertIn("@bob (post %s) [+2 attachment(s)]:\nReport attached" % support.post_id(3), text)

    def test_read_messages_of_an_empty_channel_says_so(self):
        self.assertEqual(self.ok("read_messages", {"channel": "empty-room"}), "~empty-room:\n\n(no messages)")

    def test_read_messages_limit_is_kept_between_1_and_200(self):
        for asked, sent in ((0, "1"), (-5, "1"), (7, "7"), (5000, "200"), ("3", "3")):
            self.fake.reset()
            self.ok("read_messages", {"channel": support.TOWN, "limit": asked})
            self.assertEqual(self.sent("GET", "/api/v4/channels/%s/posts" % support.TOWN)[0]["path"],
                             "/api/v4/channels/%s/posts?per_page=%s" % (support.TOWN, sent))

    def test_read_messages_default_limit_is_20(self):
        self.ok("read_messages", {"channel": support.TOWN})
        self.assertTrue(self.sent("GET", "/api/v4/channels/%s/posts" % support.TOWN)[0]["path"].endswith("per_page=20"))

    def test_read_thread_returns_the_whole_thread_oldest_first_from_any_of_its_posts(self):
        for start in (1, 2, 5):
            text = self.ok("read_thread", {"post_id": support.post_id(start)})
            self.assertEqual([b.split("\n")[1] for b in text.split("\n\n")],
                             ["Hello team", "Reply in the thread", "Second reply"])

    def test_search_messages_sends_the_terms_untouched_and_caps_the_limit_at_100(self):
        self.ok("search_messages", {"terms": 'from:bob in:town-square "reply"', "limit": 5000})
        self.assertEqual(self.sent("POST", "/api/v4/teams/")[0]["json"],
                         {"terms": 'from:bob in:town-square "reply"', "is_or_search": False, "per_page": 100, "page": 0})

    def test_search_messages_without_matches_says_so(self):
        self.assertEqual(self.ok("search_messages", {"terms": "nothing like this"}), "(no messages)")

    def test_mattermost_errors_are_passed_on_with_status_and_message(self):
        self.assertEqual(self.err("read_thread", {"post_id": support.mmid("nopost")}),
                         "Error: Mattermost 404 on GET /posts/%s/thread: Post not found" % support.mmid("nopost"))

    def test_unreachable_mattermost_is_a_clear_error(self):
        mm = server.Mattermost(support.SITE, support.TOKEN_ALICE, api_url="http://127.0.0.1:1")
        text = self.err("whoami", tools=server.Tools(mm))
        self.assertTrue(text.startswith("Error: Could not connect to Mattermost: "), text)

    def test_every_api_call_carries_the_users_token_and_the_ajax_header(self):
        self.ok("read_messages", {"channel": "@bob"})
        self.ok("send_message", {"channel": "town-square", "message": "hi",
                                 "files": [{"filename": "a.txt", "content_base64": "aGk="}]})
        self.assertGreater(len(self.fake.requests), 6)
        for r in self.fake.requests:
            self.assertEqual(r["headers"]["Authorization"], "Bearer " + support.TOKEN_ALICE, r["path"])
            self.assertEqual(r["headers"]["X-Requested-With"], "XMLHttpRequest", r["path"])
            self.assertEqual(r["headers"]["User-Agent"], "mattermost-mcp", r["path"])


class SendMessage(support.ServerCase):
    def posted(self):
        return [r["json"] for r in self.sent("POST", "/api/v4/posts")]

    def test_message_is_posted_to_the_channel_and_the_answer_has_id_and_link(self):
        text = self.ok("send_message", {"channel": "town-square", "message": "Hello **team**"})
        self.assertEqual(self.posted(), [{"channel_id": support.TOWN, "message": "Hello **team**"}])
        new_id = support.mmid("newpost", 1)
        self.assertEqual(text, "Sent to ~town-square as @alice.\npost_id: %s\nLink: https://chat.example.com/main/pl/%s"
                         % (new_id, new_id))
        self.assertEqual(self.fake.posts[new_id]["user_id"], support.ALICE)

    def test_message_to_a_user_goes_to_the_direct_channel(self):
        text = self.ok("send_message", {"channel": "@bob", "message": "hi Bob"})
        self.assertEqual(self.posted()[0]["channel_id"], support.DM_ALICE_BOB)
        self.assertTrue(text.startswith("Sent to @bob as @alice."))

    def test_signature_is_appended_after_a_blank_line(self):
        self.ok("send_message", {"channel": "town-square", "message": "Hello"}, self.tools(signature="_(via agent)_"))
        self.assertEqual(self.posted()[0]["message"], "Hello\n\n_(via agent)_")

    def test_without_a_signature_the_text_is_sent_untouched(self):
        self.ok("send_message", {"channel": "town-square", "message": "  spaced\n\ntext  "})
        self.assertEqual(self.posted()[0]["message"], "  spaced\n\ntext  ")

    def test_reply_to_a_root_post_starts_its_thread(self):
        self.ok("send_message", {"channel": "town-square", "message": "re", "reply_to": support.post_id(1)})
        self.assertEqual(self.posted()[0]["root_id"], support.post_id(1))

    def test_thread_reply_uses_the_root_id_even_when_replying_to_a_reply(self):
        self.ok("send_message", {"channel": "town-square", "message": "re", "reply_to": support.post_id(2)})
        self.assertEqual(self.posted()[0]["root_id"], support.post_id(1))

    def test_message_without_reply_to_has_no_root_id(self):
        self.ok("send_message", {"channel": "town-square", "message": "new topic"})
        self.assertNotIn("root_id", self.posted()[0])

    def test_reply_into_another_channel_is_refused_and_nothing_is_posted(self):
        text = self.err("send_message", {"channel": "town-square", "message": "re", "reply_to": support.post_id(6)})
        self.assertEqual(text, "Error: The message you are replying to is in another channel")
        self.assertEqual(self.posted(), [])

    def test_empty_message_is_refused_before_calling_mattermost(self):
        for message in ("", "   ", "\n\t"):
            self.assertEqual(self.err("send_message", {"channel": "town-square", "message": message}),
                             "Error: The message is empty")
        self.assertEqual(self.fake.requests, [])

    def test_empty_message_is_allowed_with_an_attachment(self):
        self.ok("send_message", {"channel": "town-square", "message": "",
                                 "files": [{"filename": "a.txt", "content_base64": "aGk="}]})
        self.assertEqual(len(self.posted()[0]["file_ids"]), 1)

    def test_base64_attachment_is_uploaded_to_the_channel_and_attached_to_the_post(self):
        content = bytes(range(256)) * 4
        self.ok("send_message", {"channel": "town-square", "message": "see file", "files": [
            {"filename": "data.txt", "content_base64": base64.b64encode(content).decode()}]})
        file_id = support.mmid("newfile", 1)
        self.assertEqual(self.fake.files[file_id]["content"], content)
        self.assertEqual(self.fake.files[file_id]["filename"], "data.txt")
        self.assertEqual(self.fake.files[file_id]["channel_id"], support.TOWN)
        self.assertEqual(self.fake.files[file_id]["content_type"], "text/plain")
        self.assertEqual(self.posted()[0]["file_ids"], [file_id])

    def test_local_file_is_read_and_uploaded_in_stdio_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.txt")
            with open(path, "wb") as fh:
                fh.write(b"quarterly numbers")
            self.ok("send_message", {"channel": "town-square", "message": "report", "files": [path]})
        uploaded = self.fake.files[support.mmid("newfile", 1)]
        self.assertEqual((uploaded["filename"], uploaded["content"]), ("report.txt", b"quarterly numbers"))

    def test_missing_local_file_is_refused_and_nothing_is_posted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "missing.txt")
            self.assertEqual(self.err("send_message", {"channel": "town-square", "message": "x", "files": [path]}),
                             "Error: File %s does not exist" % path)
        self.assertEqual(self.fake.requests, [])

    def test_attachment_over_20_mb_is_refused_and_nothing_is_uploaded(self):
        too_big = base64.b64encode(bytes(server.MAX_FILE + 1)).decode()
        text = self.err("send_message", {"channel": "town-square", "message": "x",
                                         "files": [{"filename": "big.bin", "content_base64": too_big}]})
        self.assertEqual(text, "Error: big.bin exceeds 20 MB")
        self.assertEqual(self.fake.requests, [])

    def test_the_attachment_limit_is_20_mb(self):
        self.assertEqual(server.MAX_FILE, 20 * 1024 * 1024)

    def test_local_paths_are_refused_in_http_mode(self):
        tools = self.tools(local_files=False)
        text = self.err("send_message", {"channel": "town-square", "message": "x", "files": [__file__]}, tools)
        self.assertEqual(text, "Error: On this server attachments are sent as {filename, content_base64}")
        self.assertEqual(self.fake.requests, [])

    def test_http_mode_describes_attachments_as_filename_plus_base64(self):
        send = [t for t in self.tools(local_files=False).list() if t["name"] == "send_message"][0]
        files = send["inputSchema"]["properties"]["files"]
        self.assertEqual(files["items"]["required"], ["filename", "content_base64"])

    def test_invalid_base64_is_refused(self):
        text = self.err("send_message", {"channel": "town-square", "message": "x",
                                         "files": [{"filename": "a.txt", "content_base64": "not base64!"}]})
        self.assertEqual(text, "Error: Invalid content_base64 in a.txt")
        self.assertEqual(self.fake.requests, [])

    def test_an_attachment_that_is_neither_path_nor_object_is_refused(self):
        self.assertEqual(self.err("send_message", {"channel": "town-square", "message": "x", "files": [42]}),
                         "Error: Invalid attachment format")

    def test_at_most_ten_attachments_are_sent(self):
        files = [{"filename": "f%d.txt" % i, "content_base64": "aGk="} for i in range(12)]
        self.ok("send_message", {"channel": "town-square", "message": "many", "files": files})
        self.assertEqual(len(self.sent("POST", "/api/v4/files")), 10)
        self.assertEqual(len(self.posted()[0]["file_ids"]), 10)

    def test_attachment_without_a_name_gets_a_default_name(self):
        self.ok("send_message", {"channel": "town-square", "message": "x", "files": [{"content_base64": "aGk="}]})
        self.assertEqual(self.fake.files[support.mmid("newfile", 1)]["filename"], "file")

    def test_filename_cannot_break_out_of_the_upload_headers(self):
        self.ok("send_message", {"channel": "town-square", "message": "x", "files": [
            {"filename": 'a"; name="channel_id"\r\nX-Injected: 1\r\n\r\nb.txt', "content_base64": "aGk="}]})
        uploaded = self.fake.files[support.mmid("newfile", 1)]
        self.assertEqual(uploaded["channel_id"], support.TOWN)
        self.assertEqual(uploaded["content"], b"hi")
        self.assertNotIn('"', uploaded["filename"])
        self.assertNotIn("\n", uploaded["filename"])

    def test_only_who_and_where_is_logged_never_the_text(self):
        self.ok("send_message", {"channel": "@bob", "message": "TOP SECRET CONTENT"})
        self.assertEqual(self.logs, ["send_message by @alice -> @bob (post %s)" % support.mmid("newpost", 1)])

    def test_a_channel_i_am_not_a_member_of_cannot_be_written_to(self):
        # Carol knows the id of a private channel she is not in: Mattermost decides, not this server.
        text = self.err("send_message", {"channel": support.SECRET, "message": "let me in"},
                        self.tools(token=support.TOKEN_CAROL))
        self.assertIn("Cannot find channel", text)
        self.assertEqual(self.posted(), [])


class EditAndReact(support.ServerCase):
    def test_edit_message_patches_only_the_text_of_the_post(self):
        self.assertEqual(self.ok("edit_message", {"post_id": support.post_id(1), "message": "Fixed text"}),
                         "Message %s edited." % support.post_id(1))
        patch = self.sent("PUT", "/api/v4/posts/")[0]
        self.assertEqual(patch["path"], "/api/v4/posts/%s/patch" % support.post_id(1))
        self.assertEqual(patch["json"], {"message": "Fixed text"})
        self.assertEqual(self.fake.posts[support.post_id(1)]["message"], "Fixed text")

    def test_editing_someone_elses_message_reports_what_mattermost_said(self):
        text = self.err("edit_message", {"post_id": support.post_id(2), "message": "not mine"})
        self.assertEqual(text, "Error: Mattermost 403 on PUT /posts/%s/patch: "
                               "You do not have the appropriate permissions." % support.post_id(2))
        self.assertEqual(self.fake.posts[support.post_id(2)]["message"], "Reply in the thread")

    def test_edit_is_logged_without_the_text(self):
        self.ok("edit_message", {"post_id": support.post_id(1), "message": "TOP SECRET CONTENT"})
        self.assertEqual(self.logs, ["edit_message by @alice (post %s)" % support.post_id(1)])

    def test_add_reaction_strips_colons_and_spaces_from_the_emoji_name(self):
        for given in (":thumbsup:", "thumbsup", "  :thumbsup:  ", "thumbsup:"):
            self.fake.reset()
            self.assertEqual(self.ok("add_reaction", {"post_id": support.post_id(1), "emoji": given}),
                             "Reaction :thumbsup: added.")
            self.assertEqual(self.fake.reactions, [{"user_id": support.ALICE, "post_id": support.post_id(1),
                                                    "emoji_name": "thumbsup"}])

    def test_reaction_to_an_unknown_post_reports_what_mattermost_said(self):
        text = self.err("add_reaction", {"post_id": support.mmid("nopost"), "emoji": "thumbsup"})
        self.assertEqual(text, "Error: Mattermost 404 on POST /reactions: Post not found")


class FindPeople(support.ServerCase):
    """The optional company directory: only there when MATTERMOST_PEOPLE_PATH is set."""

    def directory(self, **kw):
        return self.tools(people_path=support.PEOPLE_PATH, **kw)

    def people_requests(self):
        return [r for r in self.fake.requests if r["path"].startswith(support.PEOPLE_PATH)]

    def test_find_people_is_not_listed_without_a_people_path(self):
        for tools in (self.tools(), self.tools(people_path=None), self.tools(people_path="")):
            self.assertNotIn("find_people", [t["name"] for t in tools.list()])

    def test_find_people_is_not_callable_without_a_people_path(self):
        self.assertEqual(self.err("find_people", {"query": "alice"}), "Error: Unknown or disabled tool: find_people")
        self.assertEqual(self.fake.requests, [])

    def test_find_people_is_listed_with_a_people_path(self):
        names = [t["name"] for t in self.directory().list()]
        self.assertEqual(names[:3], ["whoami", "list_channels", "find_people"])
        self.assertEqual(len(names), 10)

    def test_find_people_is_a_read_tool_available_in_read_only_mode(self):
        self.assertIn("find_people", [t["name"] for t in self.directory(read_only=True).list()])

    def test_the_environment_variable_switches_the_tool_on(self):
        listing = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
        for value, listed in ((None, False), ("", False), ("  ", False), (support.PEOPLE_PATH, True)):
            session = support.play_stdio(server, self.fake, {"env": self.env(MATTERMOST_PEOPLE_PATH=value),
                                                             "input": listing})
            names = [t["name"] for t in session["steps"][0]["output"]["result"]["tools"]]
            self.assertEqual("find_people" in names, listed, repr(value))

    def test_people_path_that_is_not_a_path_stops_the_server_at_startup(self):
        for value in ("plugins/x/people", "https://directory.example.com/people", "@other.example.com/people"):
            run = support.run_main(server, self.env(MATTERMOST_PEOPLE_PATH=value))
            self.assertEqual(run["exit"], "MATTERMOST_PEOPLE_PATH must be a path on the Mattermost server, "
                                          "starting with /", value)

    def test_description_is_a_generic_company_directory(self):
        described = {t["name"]: t["description"] for t in self.directory().list()}
        self.assertTrue(described["find_people"].startswith("Company directory: finds people by name, job title"))

    def test_request_goes_to_the_configured_path_on_the_mattermost_server_with_the_users_token(self):
        self.ok("find_people", {"query": "alice"}, self.directory())
        (request,) = self.fake.requests
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["path"], support.PEOPLE_PATH + "?limit=15&q=alice")
        self.assertEqual(request["headers"]["Authorization"], "Bearer " + support.TOKEN_ALICE)
        self.assertEqual(request["headers"]["X-Requested-With"], "XMLHttpRequest")

    def test_each_selector_becomes_its_query_parameter(self):
        for arguments, query in (({"query": "ana maria"}, "limit=15&q=ana+maria"),
                                 ({"skill": "python"}, "limit=15&skill=python"),
                                 ({"department": "Finance"}, "limit=15&department=Finance"),
                                 ({"absent_today": True}, "limit=15&absent=1")):
            self.fake.reset()
            self.ok("find_people", arguments, self.directory())
            self.assertEqual(self.people_requests()[0]["path"], support.PEOPLE_PATH + "?" + query)

    def test_only_one_selector_is_sent_skill_then_department_then_absent_then_query(self):
        everything = {"skill": "python", "department": "Finance", "absent_today": True, "query": "x"}
        for dropped, query in ((), "skill=python"), (("skill",), "department=Finance"), \
                (("skill", "department"), "absent=1"), (("skill", "department", "absent_today"), "q=x"):
            self.fake.reset()
            self.call("find_people", {k: v for k, v in everything.items() if k not in dropped}, self.directory())
            self.assertEqual(self.people_requests()[0]["path"], support.PEOPLE_PATH + "?limit=15&" + query)

    def test_limit_is_kept_between_1_and_50(self):
        for asked, sent in ((0, 1), (3, 3), (500, 50)):
            self.fake.reset()
            self.ok("find_people", {"query": "example", "limit": asked}, self.directory())
            self.assertEqual(self.people_requests()[0]["path"], support.PEOPLE_PATH + "?limit=%d&q=example" % sent)

    def test_a_selector_is_required(self):
        for arguments in ({}, {"query": ""}, {"absent_today": False}):
            self.assertEqual(self.err("find_people", arguments, self.directory()),
                             "Error: Specify query, skill, department or absent_today")
        self.assertEqual(self.fake.requests, [])

    def test_each_person_is_one_line_with_the_fields_that_are_present(self):
        lines = self.ok("find_people", {"query": "example"}, self.directory()).split("\n")
        self.assertEqual(lines, [
            "4 result(s):",
            "- Alice Example | @alice | Engineer | Engineering | manager: Carol Example (@carol) | phone: 101 | "
            "mobile: 555-0100 | email: mailbox-of-alice | location: Head office | ABSENT until 2026-01-15 | "
            "knows about: python, mattermost",
            "- Bob Example | @bob | Accountant | Finance | manager: Dana Example | phone: 102 | ABSENT today",
            "- Carol Example | Engineering | knows about: design",
            "- Dana Example",
        ])

    def test_total_comes_from_the_directory_even_when_fewer_people_are_returned(self):
        lines = self.ok("find_people", {"query": "example", "limit": 2}, self.directory()).split("\n")
        self.assertEqual(lines[0], "4 result(s):")
        self.assertEqual(len(lines), 3)

    def test_no_match_says_so(self):
        self.assertEqual(self.ok("find_people", {"query": "nobody-here"}, self.directory()),
                         "No results in the directory.")

    def test_a_missing_endpoint_means_the_directory_is_not_available(self):
        tools = self.tools(people_path="/plugins/com.example.missing/api/v1/people")
        self.assertEqual(self.err("find_people", {"query": "alice"}, tools),
                         "Error: The directory is not available (plugin not installed or disabled)")

    def test_other_failures_report_the_status_code(self):
        self.assertEqual(self.err("find_people", {"query": "boom"}, self.directory()),
                         "Error: Directory not available (500)")

    def test_a_rejected_token_is_an_expired_session(self):
        tools = self.directory(token=support.TOKEN_UNKNOWN)
        with self.assertRaises(server.MMAuthError) as raised:
            tools.call("find_people", {"query": "alice"})
        self.assertEqual(str(raised.exception), "Mattermost session invalid or expired")


class InputHardening(support.ServerCase):
    """Whatever the model passes, it cannot reach another API path than the intended one."""

    BAD_IDS = ["", "short", "../../users/me", "post0000000000000000000001/../x", "POST0000000000000000000001",
               "post0000000000000000000001\n", " post0000000000000000000001", "post000000000000000000000ñ",
               "post00000000000000000000011", "%2e%2e%2f" + "a" * 17, 12345, None, ["post0000000000000000000001"]]

    def test_read_thread_refuses_a_post_id_that_is_not_a_mattermost_id(self):
        for bad in self.BAD_IDS:
            self.assertEqual(self.err("read_thread", {"post_id": bad}),
                             "Error: post_id is not a valid Mattermost id (26 lowercase letters or digits)", repr(bad))
        self.assertEqual(self.fake.requests, [])

    def test_edit_message_refuses_a_post_id_that_is_not_a_mattermost_id(self):
        for bad in self.BAD_IDS:
            self.assertEqual(self.err("edit_message", {"post_id": bad, "message": "x"}),
                             "Error: post_id is not a valid Mattermost id (26 lowercase letters or digits)", repr(bad))
        self.assertEqual(self.fake.requests, [])

    def test_send_message_refuses_a_reply_to_that_is_not_a_mattermost_id(self):
        for bad in self.BAD_IDS:
            if not bad:
                continue                                     # empty means "not a reply"
            text = self.err("send_message", {"channel": "town-square", "message": "x", "reply_to": bad})
            self.assertEqual(text, "Error: reply_to is not a valid Mattermost id (26 lowercase letters or digits)",
                             repr(bad))
        self.assertEqual(self.fake.requests, [])

    def test_send_message_treats_an_empty_reply_to_as_no_reply(self):
        for empty in ("", None):
            self.ok("send_message", {"channel": "town-square", "message": "x", "reply_to": empty})
        self.assertTrue(all("root_id" not in r["json"] for r in self.sent("POST", "/api/v4/posts")))

    def test_real_ids_are_accepted(self):
        self.assertEqual(server.check_id("post_id", support.post_id(1)), support.post_id(1))
        self.ok("read_thread", {"post_id": support.post_id(1)})
        self.ok("edit_message", {"post_id": support.post_id(1), "message": "x"})
        self.ok("send_message", {"channel": "town-square", "message": "x", "reply_to": support.post_id(1)})

    def test_username_is_percent_encoded_as_one_path_segment(self):
        self.err("read_messages", {"channel": "@../../channels/" + support.SECRET})
        self.err("read_messages", {"channel": "@bob/../carol?x=1#y"})
        self.assertEqual([r["path"] for r in self.fake.requests],
                         ["/api/v4/users/username/..%2F..%2Fchannels%2F" + support.SECRET,
                          "/api/v4/users/username/bob%2F..%2Fcarol%3Fx%3D1%23y"])

    def test_channel_name_is_percent_encoded_as_one_path_segment(self):
        self.err("read_messages", {"channel": "main/../../../users/me"})
        self.err("read_messages", {"channel": "town-square?page=2#frag"})
        by_name = [r["path"] for r in self.fake.requests if "/channels/name/" in r["path"]]
        prefix = "/api/v4/teams/%s/channels/name/" % support.TEAM_MAIN["id"]
        self.assertEqual(by_name, [prefix + "..%2F..%2F..%2Fusers%2Fme", prefix + "town-square%3Fpage%3D2%23frag"])

    def test_no_request_ever_leaves_the_intended_endpoints(self):
        hostile = ["../../../api/v4/users", "@../admin", "~../../system/ping", "main/..", "a/b/c/d", "%2e%2e/x"]
        for ref in hostile:
            self.call("read_messages", {"channel": ref})
            self.call("send_message", {"channel": ref, "message": "x"})
        allowed = ("/api/v4/users/username/", "/api/v4/users/me/teams", "/api/v4/teams/%s/channels/name/"
                   % support.TEAM_MAIN["id"])
        for r in self.fake.requests:
            self.assertTrue(r["path"].startswith(allowed), r["path"])
            self.assertNotIn("..", r["path"].split("/"))
        self.assertEqual(self.sent("POST", "/api/v4/posts"), [])


if __name__ == "__main__":
    unittest.main()
