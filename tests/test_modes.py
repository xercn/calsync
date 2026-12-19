"""Per-calendar modes: offline integration with in-memory providers and temporary state."""
import subprocess
import itertools
import unittest
from pathlib import Path
from unittest import mock

import test_managed as tm
import test_twoway as tw
from calsync import cli, config, managed, render, sync, twoway


class DirectionTest(unittest.TestCase):
    def setUp(self):
        clock = mock.patch.object(tw, "CLOCK", itertools.count(1))
        clock.start()
        self.addCleanup(clock.stop)
        tw.EngineTest.setUp(self)
    run_once = tw.EngineTest.run_once
    titles = tw.EngineTest.titles

    def forbid(self, provider, methods):
        for method in methods:
            p = mock.patch.object(provider, method, side_effect=AssertionError("forbidden write: " + method))
            p.start()
            self.addCleanup(p.stop)

    def test_g2o_no_google_writes_and_native_outlook_untouched(self):
        self.m.mode = "g2o"
        native = self.o.add("native")
        g = self.g.add("source")
        self.forbid(self.g, ("insert", "patch", "delete"))
        self.assertEqual(self.run_once(), "+o=1")
        self.assertEqual(self.g.ev[g["id"]].get("extendedProperties"), None)
        self.assertEqual(self.run_once(), "no changes")
        self.g.ev[g["id"]]["summary"] = "source changed"
        self.assertEqual(self.run_once(), "~o=1")
        self.g.ev.clear()
        self.assertEqual(self.run_once(), "-o=1")
        self.assertEqual(list(self.o.ev), [native["id"]])

    def test_o2g_no_outlook_writes_and_native_google_untouched(self):
        self.m.mode = "o2g"
        self.g.add("native")
        o = self.o.add("source")
        self.forbid(self.o, ("create_event", "patch_event", "delete_event"))
        self.assertEqual(self.run_once(), "+g=1")
        self.o.ev[o["id"]]["subject"] = "source changed"
        self.assertEqual(self.run_once(), "~g=1")
        self.o.ev.clear()
        self.assertEqual(self.run_once(), "-g=1")
        self.assertEqual(self.titles(), ([], ["native"]))

    def test_one_way_alias_uses_same_direction(self):
        self.m.mode = "one-way"
        self.g.add("native")
        self.o.add("source")
        self.forbid(self.o, ("create_event", "patch_event", "delete_event"))
        self.assertEqual(self.run_once(), "+g=1")

    def test_all_mode_switches_carry_pairs_without_duplicates(self):
        self.g.add("google source")
        self.m.mode = "g2o"
        self.run_once()
        for mode in ("two-way", "o2g", "g2o", "one-way", "two-way"):
            self.m.mode = mode
            self.assertEqual(self.run_once(), "no changes")
            self.assertEqual(len(self.state.pairs("m1")), 1)
            self.assertEqual(tuple(map(len, (self.o.ev, self.g.ev))), (1, 1))

    def test_source_wins_over_modified_replica(self):
        for mode in ("g2o", "o2g"):
            with self.subTest(mode=mode):
                self.setUp()
                self.m.mode = mode
                (self.g if mode == "g2o" else self.o).add("source")
                self.run_once()
                p = self.state.pairs("m1")[0]
                if mode == "g2o":
                    self.o.ev[p.o_id]["subject"] = "replica changed"
                else:
                    self.g.ev[p.g_id]["summary"] = "replica changed"
                self.run_once()
                self.assertEqual(self.titles(), (["source"], ["source"]))

    def test_deleted_source_wins_over_modified_replica(self):
        self.m.mode = "g2o"
        g = self.g.add("source")
        self.run_once()
        self.o.ev[self.state.pairs("m1")[0].o_id]["subject"] = "replica changed"
        del self.g.ev[g["id"]]
        self.assertEqual(self.run_once(), "-o=1")
        self.assertEqual(self.titles(), ([], []))

    def test_directional_delete_guard(self):
        self.m.mode = "g2o"
        for i in range(12):
            self.g.add(str(i))
        self.run_once()
        self.g.ev.clear()
        self.assertIn("would delete 12 Outlook events", self.run_once())
        self.assertEqual(len(self.o.ev), 12)

    def instance_engine(self, mode, *, have_o=True, have_g=True, auth=False):
        self.m.mode = mode
        o = self.o.add("master", isOrganizer=not auth)
        g = self.g.add("master")
        eng = twoway.Engine(graph=self.o, gcal=self.g, state=self.state, cfg=self.cfg, mapping=self.m,
                            mid="m1", cal_id="cal", narrow=sync.windows(self.cfg, tw.NOW)[0],
                            wide=sync.windows(self.cfg, tw.NOW)[1])
        eng._store(o, g, "series")
        p = self.state.pairs("m1")[0]
        oi = self.o.add("Outlook instance", type="exception", seriesMasterId=o["id"], originalStart="2026-10-20T01:00:00Z")
        gi = self.g.add("Google instance")
        gi["originalStartTime"] = {"dateTime":"2026-10-20T01:00:00Z"}
        eng.o_inst = {o["id"]: [oi] if have_o else []}
        self.g.instances = lambda *a: [gi] if have_g else []
        return eng, p, o, g, oi, gi

    def test_g2o_instance_edits_never_write_google_even_for_others_meeting(self):
        eng, p, o, g, oi, gi = self.instance_engine("g2o", auth=True)
        self.forbid(self.g, ("insert", "patch", "delete"))
        eng._plan_instances(p, o, g)
        eng.execute()
        self.assertEqual(eng.errors, [])
        self.assertEqual(self.o.ev[oi["id"]]["subject"], "Google instance")

    def test_g2o_cancelled_google_instance_only_deletes_outlook(self):
        eng, p, o, g, oi, gi = self.instance_engine("g2o", have_g=False, auth=True)
        self.forbid(self.g, ("insert", "patch", "delete"))
        eng._plan_instances(p, o, g)
        eng.execute()
        self.assertNotIn(oi["id"], self.o.ev)
        self.assertEqual(eng.errors, [])

    def test_g2o_restores_missing_outlook_instance_once(self):
        eng, p, o, g, oi, gi = self.instance_engine("g2o", have_o=False)
        self.forbid(self.g, ("insert", "patch", "delete"))
        eng._plan_instances(p, o, g)
        self.assertEqual(eng.counts, {"+oi":1})
        eng.execute()
        self.assertEqual(eng.errors, [])
        eng.actions, eng.counts = [], {}
        eng._plan_instances(p, o, g)
        self.assertEqual(eng.counts, {})

    def restored_series(self):
        eng, p, o, g, oi, gi = self.instance_engine("g2o", have_o=False)
        o.update(type="seriesMaster", recurrence=tw.recur.rrule_to_graph(
            ["RRULE:FREQ=DAILY;COUNT=3"], tw.date(2026, 10, 20)))
        g["recurrence"] = ["RRULE:FREQ=DAILY;COUNT=3"]
        self.g.ev[g["id"]].update(g)
        del self.o.ev[oi["id"]]
        self.g.ev.pop(gi["id"])
        eng._store(o, g, "series")
        eng._plan_instances(p, o, g)
        eng.execute()
        self.assertEqual(eng.errors, [])
        restored = self.state.mirror_rows(eng._restore_mid(p))
        self.assertEqual(len(restored), 1)
        return eng, p, o, g, next(iter(restored.values()))[0]

    def test_restored_occurrence_removed_after_mode_switch_and_series_delete(self):
        for mode in ("o2g", "two-way"):
            with self.subTest(mode=mode):
                self.setUp()
                eng, p, o, g, replacement = self.restored_series()
                self.m.mode = mode
                del self.o.ev[o["id"]]
                self.g.instances = lambda *a: []
                self.assertEqual(self.run_once(), "-g=1 -oi=1")
                self.assertNotIn(replacement, self.o.ev)
                self.assertEqual(self.state.mirror_rows(eng._restore_mid(p)), {})
                self.assertEqual(self.state.pairs("m1"), [])
                self.assertEqual(self.run_once(), "no changes")
                self.assertEqual(self.titles(), ([], []))

    def test_restored_occurrence_removed_before_recreating_outlook_series(self):
        eng, p, o, g, replacement = self.restored_series()
        del self.o.ev[o["id"]]
        self.g.instances = lambda *a: []
        self.assertEqual(self.run_once(), "+o=1 -oi=1")
        self.assertNotIn(replacement, self.o.ev)
        self.assertEqual(self.state.mirror_rows(eng._restore_mid(p)), {})
        self.assertEqual((len(self.o.ev), len(self.g.ev)), (1, 1))
        recreated = next(iter(self.o.ev.values()))
        self.assertIn("recurrence", recreated)
        # The real Graph response identifies recurring creates as seriesMaster.
        recreated["type"] = "seriesMaster"
        self.assertEqual(self.run_once(), "no changes")

    def test_restored_occurrence_removed_when_both_masters_gone(self):
        eng, p, o, g, replacement = self.restored_series()
        del self.o.ev[o["id"]]
        del self.g.ev[g["id"]]
        self.g.instances = lambda *a: []
        self.assertEqual(self.run_once(), "-oi=1")
        self.assertNotIn(replacement, self.o.ev)
        self.assertEqual(self.state.mirror_rows(eng._restore_mid(p)), {})
        self.assertEqual(self.state.pairs("m1"), [])
        self.assertEqual(self.run_once(), "no changes")

    def test_restore_cleanup_failure_keeps_pair_and_rows_for_retry(self):
        eng, p, o, g, replacement = self.restored_series()
        del self.o.ev[o["id"]]
        del self.g.ev[g["id"]]
        self.g.instances = lambda *a: []
        eng.actions, eng.counts = [], {}
        eng.plan()
        with mock.patch.object(self.o, "delete_event", side_effect=OSError("offline failure")):
            eng.execute()
        self.assertTrue(eng.errors)
        self.assertEqual(len(self.state.pairs("m1")), 1)
        self.assertTrue(self.state.mirror_rows(eng._restore_mid(p)))
        self.assertEqual(self.run_once(), "-oi=1")
        self.assertNotIn(replacement, self.o.ev)

    def test_restore_cleanup_dry_run_preserves_pair_and_counts_outlook_deletes(self):
        eng, p, o, g, replacement = self.restored_series()
        del self.o.ev[o["id"]]
        del self.g.ev[g["id"]]
        eng.dry = True
        eng.actions, eng.counts = [], {}
        with mock.patch.object(self.o, "delete_event", side_effect=AssertionError("dry-run write")):
            eng.plan()
        self.assertEqual(eng.counts, {"-oi":1})
        self.assertIn(replacement, self.o.ev)
        self.assertEqual(len(self.state.pairs("m1")), 1)
        self.assertTrue(self.state.mirror_rows(eng._restore_mid(p)))

    def test_o2g_instance_edits_and_cancellation_never_write_outlook(self):
        eng, p, o, g, oi, gi = self.instance_engine("o2g")
        self.forbid(self.o, ("create_event", "patch_event", "delete_event"))
        eng._plan_instances(p, o, g)
        eng.execute()
        self.assertEqual(self.g.ev[gi["id"]]["summary"], "Outlook instance")
        eng.actions, eng.counts, eng.o_inst = [], {}, {}
        eng._plan_instances(p, o, g)
        eng.execute()
        self.assertNotIn(gi["id"], self.g.ev)
        self.assertEqual(eng.errors, [])


class ModelTest(tm.Base):
    def setUp(self):
        super().setUp()
        clock = mock.patch.object(tw, "CLOCK", itertools.count(1))
        clock.start()
        self.addCleanup(clock.stop)

    def body(self, mode="g2o", name="Calendar", b=False, gid=tm.A_TW):
        return {"calendars":[{"name":name,"google_id":gid,"a_mode":mode,"b_merge":b}],"mirrors":[]}

    def test_seed_normalizes_to_handwritten_config(self):
        # The ninth hand-written A entry is Todoist; B remains an independent list.
        a_targets = {"Calendar": tm.A_TW}
        a_targets.update({name: name.lower() + "@group.calendar.google.com" for name in
                          ("Personal", "Krow", "Work", "Family", "Travel", "Projects", "Reminders", "Todoist")})
        b_sources = {"Calendar", "Personal", "Krow", "Todoist"}
        with open(self.path, "a") as f:
            for name, target in list(a_targets.items())[1:]:
                f.write(f'\n[[sync]]\nname = "A-{name}"\nsource = "{name}"\n'
                        f'target = "{target}"\nmode = "two-way"\n')
            for name in ("Krow", "Todoist"):
                f.write(f'\n[[sync]]\nname = "B-{name}"\nsource = "{name}"\ntarget = "{tm.B}"\n')
        self.cfg = config.load(self.path)
        handwritten = [m for m in self.cfg.mappings if m.target != tm.B]
        self.assertEqual(len(handwritten), 9)
        self.assertEqual(handwritten[-1].name, "A-Todoist")
        self.assertTrue(all(m.mode == "two-way" for m in handwritten))
        before = managed.normalize(managed.current_body(self.cfg))
        expected = {"calendars": [
            {"name": name, "google_id": target, "a_mode": "two-way", "b_merge": name in b_sources}
            for name, target in a_targets.items()], "mirrors": before["mirrors"]}
        self.assertEqual(before, managed.normalize(expected))
        self.seed()
        after = managed.normalize(managed.current_body(self.cfg))
        self.assertEqual(before, after)
        self.assertEqual(before, managed.normalize(managed.local(self.cfg)["body"]))
        self.assertEqual(sum(m.target == tm.A_TW for m in self.cfg.mappings), 1)
        self.assertEqual(next(m for m in self.cfg.mappings if m.target == tm.A_TW).name, "A-Calendar")
        self.assertEqual({(m.source, m.target, m.mode) for m in self.cfg.mappings},
                         {(name, target, "two-way") for name, target in a_targets.items()} |
                         {(name, tm.B, "one-way") for name in b_sources})
        self.assertEqual(len(self.cfg.mappings), 9 + len(b_sources))

    def test_v2_roundtrip_all_modes_and_independent_b(self):
        for mode in ("off", "g2o", "o2g", "two-way"):
            for b in (True, False):
                body = self.body(mode, b=b)
                cfg = config.load_with_managed(self.path, managed.to_toml(body, tm.B, "/s"))
                self.assertEqual(managed.normalize(managed.current_body(cfg)), managed.normalize(body))
                a = [m for m in cfg.mappings if m.target == tm.A_TW]
                self.assertEqual(len(a), int(mode != "off"))
                self.assertEqual(any(m.name == "B-Calendar" for m in cfg.mappings), b)
                if mode != "off":
                    self.assertEqual(a[0].mode, mode)

    def test_v1_read_keeps_handwritten_a(self):
        old = {"b_merge":["Krow"],"mirrors":[]}
        self.cycle(confirmed={"id":1,"body":old})
        self.assertEqual(self.posted("/agent/applied")[-1]["ok"], True)
        self.assertTrue(any(m.name == "A-Outlook" for m in self.cfg.mappings))
        self.assertEqual(managed.local(self.cfg)["body"], old)

    def test_v1_applied_migration_reports_a_mode_changes_and_stops(self):
        with open(self.path, "a") as f:
            f.write('\n[[sync]]\nname="A-Todoist"\nsource="Todoist"\n'
                    'target="todoist@group.calendar.google.com"\nmode="two-way"\n')
        self.cfg = config.load(self.path)
        self.ctx.graph.cals.append({"name":"Todoist", "id":"c-todoist", "canEdit":True})
        self.ctx.graph.ev["c-cal"] = {}
        self.cycle(confirmed={"id":1,"body":{"b_merge":["Calendar"],"mirrors":[]}})
        self.assertTrue(self.posted("/agent/applied")[-1]["ok"])
        body = managed.current_body(self.cfg)
        for c in body["calendars"]:
            c["a_mode"] = "g2o"
        self.cycle(draft={"id":2,"body":body})
        preview = self.posted("/agent/preview")[-1]
        self.assertEqual(preview["errors"], [])
        self.assertEqual({r["name"]:r["state"] for r in preview["rows"] if r["kind"] == "a"},
                         {"A-Calendar":"mode-change", "A-Todoist":"mode-change"})
        for c in body["calendars"]:
            c["a_mode"] = "off"
        self.cycle(draft={"id":3,"body":body})
        preview = self.posted("/agent/preview")[-1]
        self.assertEqual({r["name"] for r in preview["rows"] if r["state"] == "stop"},
                         {"A-Calendar", "A-Todoist"})
        self.cycle(confirmed={"id":3,"body":body,"preview":preview})
        self.assertTrue(self.posted("/agent/applied")[-1]["ok"])
        self.assertEqual({lo["name"] for lo in managed.local(self.cfg)["leftovers"] if lo["kind"] == "a"},
                         {"A-Calendar", "A-Todoist"})
        self.assertTrue(all(lo["mode"] == "two-way" for lo in managed.local(self.cfg)["leftovers"] if lo["kind"] == "a"))
        self.assertFalse(any(m.target != tm.B for m in self.cfg.mappings))

    def test_inventory_inexpressible_mappings_surface_error_without_crash(self):
        for option, message in (("duplicate", "multiple A targets"),
                                ("reminders", "cannot express A options"),
                                ("prefix", "cannot express A options")):
            with self.subTest(option=option):
                raw = config.read_raw(self.path)
                extra = dict(raw["sync"][0], name="A-Alternate", target="other@gmail.com")
                if option == "duplicate":
                    raw["sync"].append(extra)
                else:
                    raw["sync"][0][option] = "none" if option == "reminders" else "[Outlook] "
                    if option == "prefix":
                        raw["sync"][0]["mode"] = "one-way"
                cfg = config.parse(raw, self.path)
                managed.upload_inventory(cfg, self.ctx, log=lambda *a:None)
                inv = self.posted("/agent/inventory")[-1]
                self.assertIsNone(inv["current"])
                self.assertIn(message, inv["current_error"])
                self.assertIn("outlook", inv)
                self.assertIn(tm.A_TW, inv["google_access"])

    def test_handwritten_one_way_uses_legacy_planner_and_preserves_prefix(self):
        for managed_section in (False, True):
            with self.subTest(managed=managed_section):
                raw = config.read_raw(self.path)
                raw.pop("mirror", None)
                raw["sync"] = [dict(name="B-Calendar", source="Calendar", target=tm.B,
                                    prefix="[Outlook] "),
                               dict(name="Custom", source="Personal", target=tm.A_TW,
                                    prefix="[Outlook] ")]
                if not managed_section:
                    raw.pop("managed")
                cfg = config.parse(raw, self.path)
                with mock.patch.object(sync, "plan", wraps=sync.plan) as plan, \
                     mock.patch.object(twoway.Engine, "plan", side_effect=AssertionError("wrong planner")):
                    errs, rows = cli.sync_all(cfg, self.ctx, dry_run=False)
                self.assertEqual(errs, [])
                self.assertEqual(plan.call_count, 2)
                self.assertTrue(all(r["kind"] == "sync" for r in rows))
                self.assertTrue(self.ctx.gcal.cal[tm.B])
                self.assertTrue(all(e["summary"].startswith("[Outlook] ")
                                    for e in self.ctx.gcal.cal[tm.B].values()))

    def test_managed_pair_overrides_handwritten_pair(self):
        raw = config.read_raw(self.path)
        out = config.merge_managed(raw, {"sync":[{"source":"Calendar","target":tm.A_TW,"name":"A-Calendar","mode":"g2o"}]})
        self.assertEqual(sum(m["target"] == tm.A_TW for m in out["sync"]), 1)
        todoist_target = "todoist@group.calendar.google.com"
        raw["sync"] += [
            {"source": "Todoist", "target": todoist_target, "name": "A-Todoist", "mode": "two-way"},
            {"source": "Todoist", "target": "other@group.calendar.google.com", "name": "A-Alternate", "mode": "two-way"},
            {"source": "Other", "target": todoist_target, "name": "A-Other", "mode": "two-way"}]
        replacement = {"source": "Todoist", "target": todoist_target, "name": "Renamed", "mode": "g2o"}
        out = config.merge_managed(raw, {"sync": [replacement]})
        self.assertEqual([m for m in out["sync"] if (m["source"], m["target"]) ==
                          ("Todoist", todoist_target)], [replacement])
        self.assertIn(raw["sync"][-2], out["sync"])  # same source, different target
        self.assertIn(raw["sync"][-1], out["sync"])  # different source, same target

    def test_off_removes_a_mapping_without_touching_providers(self):
        self.seed()
        with mock.patch.object(self.ctx.gcal, "delete") as gd, mock.patch.object(self.ctx.graph, "delete_event") as od:
            self.cycle(confirmed={"id":2,"body":self.body("off")})
            gd.assert_not_called()
            od.assert_not_called()
        self.assertEqual(self.cfg.mappings, [])

    def test_preview_mode_change_stop_and_unconfigured(self):
        self.ctx.graph.ev["c-cal"] = {}
        self.cycle(draft={"id":1,"body":self.body()})
        prev = self.posted("/agent/preview")[-1]
        row = next(r for r in prev["rows"] if r["kind"] == "a")
        self.assertEqual(row["state"], "mode-change")
        self.assertTrue(all(k in row for k in ("+o","~o","-o","+g","~g","-g")))
        self.cycle(draft={"id":2,"body":self.body("off")})
        states = [r["state"] for r in self.posted("/agent/preview")[-1]["rows"]]
        self.assertIn("stop", states)
        self.assertIn("unconfigured", states)

    def test_preview_new_a_row(self):
        self.cycle(draft={"id":1,"body":self.body(name="Krow",gid="new@gmail.com")})
        row = next(r for r in self.posted("/agent/preview")[-1]["rows"] if r["name"] == "A-Krow")
        self.assertEqual(row["state"], "new")

    def test_preview_counts_a_recurring_masters_and_b_expanded_instances(self):
        graph = tw.FakeGraph()
        master = graph.add("Outlook series", type="seriesMaster", recurrence=tw.recur.rrule_to_graph(
            ["RRULE:FREQ=DAILY;COUNT=3"], tw.date(2026, 10, 20)))
        instances = [graph.add("Outlook series", start=f"2026-10-{day}T09:00",
                               end=f"2026-10-{day}T10:00", type="occurrence", seriesMasterId=master["id"])
                     for day in (20, 21, 22)]
        google_master = tw.FakeGCal().add("Google series")
        google_master["recurrence"] = ["RRULE:FREQ=DAILY;COUNT=3"]
        self.ctx.gcal.cal[tm.A_TW] = {google_master["id"]: google_master}
        # Graph calendarView expands a series; the A planner fetches its master.
        with mock.patch.object(self.ctx.graph, "calendar_view", return_value=instances), \
                mock.patch.object(self.ctx.graph, "get_event", side_effect=graph.get_event, create=True) as get, \
                mock.patch.object(sync, "windows", return_value=sync.windows(self.cfg, tw.NOW)):
            self.cycle(draft={"id": 1, "body": self.body("two-way", b=True)})
        prev = self.posted("/agent/preview")[-1]
        self.assertEqual(prev["errors"], [])
        a = next(r for r in prev["rows"] if r["name"] == "A-Calendar")
        b = next(r for r in prev["rows"] if r["name"] == "B-Calendar")
        self.assertEqual({k: a[k] for k in ("+o", "~o", "-o", "+g", "~g", "-g")},
                         {"+o": 1, "~o": 0, "-o": 0, "+g": 1, "~g": 0, "-g": 0})
        self.assertEqual((a["create"], a["update"], a["delete"]), (2, 0, 0))
        self.assertEqual((b["create"], b["update"], b["delete"]), (len(instances), 0, 0))
        get.assert_called_once_with(master["id"], self.cfg.outlook_timezone, "c-cal")

    def test_acl_missing_id_and_unshared_disable_preview_and_apply(self):
        for gid, err in (("", "缺 Google A 日历 ID"), (tm.A_TW,"Google A 未共享给 calsync")):
            with mock.patch.object(self.ctx.gcal,"check_access",return_value="not shared"):
                body = self.body(gid=gid)
                self.cycle(draft={"id":1,"body":body})
                p = self.posted("/agent/preview")[-1]
                self.assertTrue(p["confirm_disabled"])
                self.assertTrue(any(r.get("acl_error") == err for r in p["rows"]))
                self.cycle(confirmed={"id":1,"body":body})
                self.assertFalse(self.posted("/agent/applied")[-1]["ok"])

    def test_inventory_checks_access_per_google_id(self):
        with mock.patch.object(self.ctx.gcal,"check_access",return_value="denied") as access:
            managed.upload_inventory(self.cfg,self.ctx,log=lambda *a:None)
        access.assert_called_once_with(tm.A_TW)
        self.assertEqual(self.posted("/agent/inventory")[-1]["google_access"], {tm.A_TW:"denied"})

    def test_creation_permission_per_mode(self):
        for mode, b, allowed in (("g2o",False,True),("two-way",False,True),("off",True,True),("o2g",False,False)):
            with self.subTest(mode=mode,b=b):
                body = self.body(mode,name="Missing",b=b)
                cfg = config.load_with_managed(self.path,managed.to_toml(body,tm.B,"/s"))
                with mock.patch.object(self.ctx.graph,"create_calendar") as create:
                    errs, rows = cli.sync_all(cfg,self.ctx,dry_run=True,only=managed.names(body),will_create=managed.creation_names(body))
                create.assert_not_called()
                if allowed:
                    self.assertEqual(errs,[])
                    self.assertTrue(rows[0]["will_create"])
                else:
                    self.assertIn("Outlook calendar not found",errs[0])

    def test_confirmed_g2o_auto_creates_once(self):
        body = self.body(name="Missing")
        self.cycle(confirmed={"id":1,"body":body})
        self.assertTrue(self.posted("/agent/applied")[-1]["ok"])
        with mock.patch.object(self.ctx.graph,"create_calendar",wraps=self.ctx.graph.create_calendar) as create:
            for _ in range(2):
                errs, _ = cli.sync_all(self.cfg,self.ctx,dry_run=False)
                self.assertEqual(errs,[])
        create.assert_called_once_with("Missing")

    def test_side_specific_caps_on_a(self):
        self.ctx.graph.ev["c-cal"] = {}
        body = self.body("two-way")
        cfg = config.load_with_managed(self.path,managed.to_toml(body,tm.B,"/s"))
        for side in ("o","g"):
            with self.subTest(side=side), mock.patch.object(twoway.Engine,"plan",autospec=True) as plan:
                def fake(eng):
                    eng.counts = {"-"+side:11}
                    eng.pair_count = 100
                plan.side_effect = fake
                errs,_ = cli.sync_all(cfg,self.ctx,dry_run=True,caps={("a","A-Calendar",tm.A_TW+":"+side):0})
                self.assertIn("confirmed preview showed 0",errs[0])

    def test_a_leftovers_cleanup_only_replicas(self):
        body = self.body("two-way")
        self.ctx.graph.ev["c-cal"] = {}
        cfg = config.load_with_managed(self.path,managed.to_toml(body,tm.B,"/s"))
        # Use complete engine fakes so origins and replica IDs match the real engine.
        o,g = tw.FakeGraph(),tw.FakeGCal()
        native_o,native_g = o.add("O native"),g.add("G native")
        ctx = type("Ctx",(),{"graph":o,"gcal":g,"cals":[{"name":"Calendar","id":"c-cal","canEdit":True}]})()
        with mock.patch.object(sync,"windows",return_value=sync.windows(cfg,tw.NOW)):
            errs,_ = cli.sync_all(cfg,ctx,dry_run=False)
        self.assertEqual(errs,[])
        lo = managed._leftover(cfg,ctx,"a","A-Calendar",tm.A_TW,body)
        loc = {"leftovers":[lo],"body":self.body("off")}
        managed.cleanup(cfg,ctx,tm.Api(cfg),loc,{"id":1,"kind":"a","name":"A-Calendar","target":tm.A_TW,"count":2},lambda *a:None)
        self.assertTrue(self.posted("/agent/cleanup")[-1]["ok"])
        self.assertEqual(set(o.ev),{native_o["id"]})
        self.assertEqual(set(g.ev),{native_g["id"]})

    def test_disable_reenable_keeps_pair_state_without_duplicates(self):
        o, g = tw.FakeGraph(), tw.FakeGCal()
        g.add("source")
        ctx = type("Ctx", (), {"graph":o,"gcal":g,"cals":[{"name":"Calendar","id":"c-cal","canEdit":True}]})()
        for mode in ("g2o", "off", "o2g", "two-way", "g2o"):
            cfg = config.load_with_managed(self.path, managed.to_toml(self.body(mode), tm.B, "/s"))
            with mock.patch.object(sync,"windows",return_value=sync.windows(cfg,tw.NOW)):
                errs,_ = cli.sync_all(cfg,ctx,dry_run=False)
            self.assertEqual(errs,[])
            self.assertEqual((len(o.ev),len(g.ev)),(1,1))

    def test_two_way_external_management_warning_only(self):
        cfg = config.load_with_managed(self.path, managed.to_toml(self.body("two-way"), tm.B, "/s"))
        o, g = tw.FakeGraph(), tw.FakeGCal()
        for n in range(twoway.EXTERNAL_WARNING_MIN):
            g.add(str(n))
        ctx = type("Ctx", (), {"graph": o, "gcal": g, "cals": [{"name":"Calendar", "id":"c-cal", "canEdit":True}]})()
        with mock.patch.object(sync, "windows", return_value=sync.windows(cfg, tw.NOW)):
            errs, rows = cli.sync_all(cfg, ctx, dry_run=True)
        self.assertEqual(errs, [])
        self.assertIn("外部管理", rows[0]["warning"])
        self.assertEqual(rows[0]["+o"], twoway.EXTERNAL_WARNING_MIN)
        cfg.mappings[0].mode = "g2o"
        with mock.patch.object(sync, "windows", return_value=sync.windows(cfg, tw.NOW)):
            errs, rows = cli.sync_all(cfg, ctx, dry_run=True)
        self.assertNotIn("warning", rows[0])

    def test_cli_routes_o2g_through_engine(self):
        cfg = config.load_with_managed(self.path, managed.to_toml(self.body("o2g"), tm.B, "/s"))
        with mock.patch.object(sync, "plan", side_effect=AssertionError("legacy planner")), \
             mock.patch.object(twoway.Engine, "plan", autospec=True) as plan:
            plan.side_effect = lambda eng: setattr(eng, "pair_count", 0)
            errs, rows = cli.sync_all(cfg, self.ctx, dry_run=True)
        self.assertEqual(errs, [])
        plan.assert_called_once()
        self.assertEqual(rows[0]["kind"], "a")

    def test_a_cleanup_cap_retains_all_when_exceeded(self):
        body = self.body()
        lo = managed._leftover(self.cfg, self.ctx, "a", "A-Calendar", tm.A_TW, body)
        loc = {"leftovers":[lo], "body":self.body("off")}
        with mock.patch.object(managed, "_count", return_value=12), \
             mock.patch.object(self.ctx.graph, "delete_event") as od, \
             mock.patch.object(self.ctx.gcal, "delete") as gd:
            managed.cleanup(self.cfg, self.ctx, tm.Api(self.cfg), loc,
                            {"id":1,"kind":"a","name":"A-Calendar","target":tm.A_TW,"count":0}, lambda *a:None)
        od.assert_not_called()
        gd.assert_not_called()
        self.assertFalse(self.posted("/agent/cleanup")[-1]["ok"])


class WorkerPageTest(unittest.TestCase):
    def node(self, script):
        return subprocess.run(["node","--input-type=module","-e",script],capture_output=True,text=True,check=True).stdout

    def test_worker_v2_validation_and_v1_read(self):
        src = Path("worker/src/index.js").read_text().replace('import PAGE from "./page.html";', 'const PAGE = "";')
        self.node(src + '''
const v2 = validateBody({calendars:[{name:"Fresh"}],mirrors:[]},{},new Set());
if (JSON.stringify(v2.calendars[0]) !== JSON.stringify({name:"Fresh",google_id:"",a_mode:"off",b_merge:false})) throw Error("defaults");
const v1 = validateBody({b_merge:["Old"],mirrors:[]},{},new Set());
if (v1.b_merge[0] !== "Old") throw Error("v1");
for (const c of [{name:"X",a_mode:"bad"},{name:"X",google_id:"bad"}]) {
  let rejected=false; try { validateBody({calendars:[c]}, {},new Set()); } catch { rejected=true; }
  if (!rejected) throw Error("must reject invalid row");
}
''')

    def test_page_defaults_and_chips_render_offline(self):
        src = Path("worker/src/page.html").read_text().split("<script>")[1].split("</script>")[0]
        src = src.replace('load().then(tick);','')
        self.node('''
const nodes = {};
globalThis.document = {documentElement:{},querySelectorAll:()=>[],createElement:tag=>({tag,children:[],appendChild(x){this.children.push(x)},addEventListener(){},setAttribute(k,v){this[k]=v}}),createTextNode:text=>({text}),getElementById:id=>nodes[id] || (nodes[id]={addEventListener(){},setAttribute(k,v){this[k]=v}})};
''' + src + '''
S={inventory:{outlook:[{name:"Fresh",canEdit:true}],current:{calendars:[],mirrors:[]}},confirmed:null};
M=fromBody(emptyBody());
const text=JSON.stringify(bCard());
for (const t of ["Unconfigured","Calendar sync","Off","Merge into B","Google-only"]) if (!text.includes(t)) throw Error(t);
const p=JSON.stringify(previewTable([{kind:"a",name:"A-X",target:"g",state:"mode-change","+o":2},{kind:"a",name:"A-Y",target:"g",state:"precheck",acl_error:"Google A 未共享给 calsync"}]));
if (!p.includes("Mode change") || !p.includes("Google A not shared with calsync") || !p.includes("+o=2")) throw Error(p);
S.draft={id:1,preview:{confirm_disabled:true,errors:["Google A 未共享给 calsync"],rows:[]}};
if (!JSON.stringify(draftCard()).includes('"disabled":true')) throw Error("confirm not disabled");
''')
