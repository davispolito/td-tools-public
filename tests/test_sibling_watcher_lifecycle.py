"""Generated sibling routes across callback-family reconfiguration.

The mock driver honors Active; native event scheduling needs the TD replay.
"""
from types import SimpleNamespace
import unittest

from td_tools import BaseEXT, ParTemplate
from td_tools.td_mock import COMP


class Probe(BaseEXT):
    def __init__(self, owner: COMP, **options: bool) -> None:
        self.deliveries: list[str] = []
        super().__init__(owner, par_callback_on=True, defer_ready=False, **options)

    def HandleParValuesChanged(self, changes: list) -> None:
        self.deliveries.append("group")

    def HandleSeqValuesChanged(self, changes: list) -> None:
        self.deliveries.append("sequence")

    def onParFire(self) -> None:
        self.deliveries.append("pulse")


class SiblingWatcherLifecycleTests(unittest.TestCase):
    def test_reinit_reconciles_each_family_and_reuses_watchers(self) -> None:
        for groups, sequences in ((False, False), (False, True), (True, False)):
            with self.subTest(groups=groups, sequences=sequences):
                root = COMP("root")
                owner = root.create("baseCOMP", "owner")
                ParTemplate("Fire", par_type="Pulse").createPar(owner.appendCustomPage("Controls"))
                previous = Probe(owner)
                helper = root.op("owner_tdtools_callbacks")
                original = dict(helper.children)
                # Execute the generated bridge and DAT bodies, resolving the
                # current instance from owner storage just as native routing does.
                bridge: dict = {}
                exec(helper.op("tdtools_BaseEXT").text, bridge)
                module = SimpleNamespace(**bridge)

                def deliver() -> None:
                    for name, callback, payload in (
                        ("extParExec", "onPulse", owner.par.Fire),
                        ("extParGroupExec", "onValuesChanged", []),
                        ("extSeqParExec", "onValuesChanged", []),
                    ):
                        dat = helper.op(name)
                        if dat.par.active.eval():
                            namespace = {"me": dat, "mod": lambda name: module}
                            exec(dat.text, namespace)
                            namespace[callback](payload)

                for _ in range(2):
                    current = Probe(owner, enable_parGroups=groups, enable_seq=sequences)
                    deliver()
                    self.assertEqual(current.deliveries,
                                     ["pulse"] + (["group"] if groups else [])
                                     + (["sequence"] if sequences else []))
                    self.assertEqual(previous.deliveries, [])
                    self.assertEqual(dict(helper.children), original)
                    current = Probe(owner)
                    deliver()
                    self.assertEqual(current.deliveries, ["pulse", "group", "sequence"])
                    self.assertEqual(dict(helper.children), original)

    def test_direct_mode_reinit_disables_both_optional_watchers(self) -> None:
        root = COMP("root")
        owner = root.create("baseCOMP", "owner")
        Probe(owner)
        current = Probe(owner, direct_extension_callbacks=True)
        self.assertEqual({d.name: bool(d.par.active.eval()) for d in current._callback_watchers()},
                         {"extParExec": True, "extParGroupExec": False, "extSeqParExec": False})
