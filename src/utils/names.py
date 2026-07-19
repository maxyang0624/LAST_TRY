from __future__ import annotations


class NameGen:
    def __init__(self, netlist):
        self.netlist = netlist
        self.i = 0
        self.gate_names = set(netlist.gates)
        self.net_names = netlist.all_nets()

    def fresh_gate(self, kind: str) -> str:
        prefix = f"_auto_{kind}_"
        while True:
            self.i += 1
            n = f"{prefix}{self.i}"
            if n not in self.gate_names:
                self.gate_names.add(n)
                return n

    def fresh_net(self) -> str:
        while True:
            self.i += 1
            n = f"_auto_n_{self.i}"
            if n not in self.net_names:
                self.netlist.ensure_wire(n)
                self.net_names.add(n)
                return n
