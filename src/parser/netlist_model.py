from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


PRIMITIVES = {"and", "or", "nand", "nor", "not", "buf", "xor", "xnor", "dff"}
CONST0 = "1'b0"
CONST1 = "1'b1"
CONSTS = {CONST0, CONST1, "1'bx", "1'bz"}


@dataclass
class Net:
    name: str
    kind: str = "wire"


@dataclass
class Gate:
    type: str
    name: str
    output: Optional[str]
    inputs: List[str] = field(default_factory=list)
    port_map: Dict[str, str] = field(default_factory=dict)
    named: bool = False

    def clone(self) -> "Gate":
        return Gate(self.type, self.name, self.output, list(self.inputs), dict(self.port_map), self.named)

    def set_input(self, index: int, net: str) -> None:
        self.inputs[index] = net
        if self.type == "dff" and self.port_map:
            ports = ["D", "CK", "RN", "SN"]
            if index < len(ports):
                self.port_map[ports[index]] = net


@dataclass
class Netlist:
    module: str
    ports: List[str] = field(default_factory=list)
    inputs: List[str] = field(default_factory=list)
    outputs: List[str] = field(default_factory=list)
    wires: List[str] = field(default_factory=list)
    gates: Dict[str, Gate] = field(default_factory=dict)
    drivers: Dict[str, str] = field(default_factory=dict)
    fanouts: Dict[str, List[str]] = field(default_factory=dict)
    declarations: Dict[str, tuple[str, Optional[tuple[int, int]]]] = field(default_factory=dict)
    _net_names: set[str] = field(default_factory=set, repr=False)

    def clone(self) -> "Netlist":
        n = Netlist(self.module)
        n.ports = list(self.ports)
        n.inputs = list(self.inputs)
        n.outputs = list(self.outputs)
        n.wires = list(self.wires)
        n.gates = {k: g.clone() for k, g in self.gates.items()}
        n.declarations = dict(self.declarations)
        n.rebuild()
        return n

    def all_nets(self) -> set[str]:
        if not self._net_names:
            self._net_names = set(self.inputs) | set(self.outputs) | set(self.wires)
        return self._net_names

    def ensure_wire(self, name: str) -> None:
        if is_const(name) or name in self.all_nets():
            return
        self.wires.append(name)
        self._net_names.add(name)
        self.declarations.setdefault(name, ("wire", None))

    def add_gate(self, gate: Gate) -> None:
        self.gates[gate.name] = gate
        if gate.output:
            self.ensure_wire(gate.output)
        for pin in gate.inputs:
            self.ensure_wire(pin)
        self.rebuild()

    def remove_gate(self, name: str) -> None:
        self.gates.pop(name, None)
        self.rebuild()

    def rebuild(self) -> None:
        self._net_names = set(self.inputs) | set(self.outputs) | set(self.wires)
        self.drivers = {}
        self.fanouts = {}
        for name, gate in self.gates.items():
            if gate.output and not is_const(gate.output):
                self.drivers[gate.output] = name
            for net in gate.inputs:
                if not is_const(net):
                    self.fanouts.setdefault(net, []).append(name)

    def gate_output(self, gate_name: str) -> Optional[str]:
        gate = self.gates.get(gate_name)
        return gate.output if gate else None

    def sinks(self, net: str) -> List[str]:
        return list(self.fanouts.get(net, []))

    def load_pins(self, net: str) -> List[tuple[str, int]]:
        pins = []
        for gate_name in dict.fromkeys(self.fanouts.get(net, [])):
            gate = self.gates.get(gate_name)
            if gate:
                pins.extend((gate_name, index) for index, pin in enumerate(gate.inputs) if pin == net)
        return pins

    def resolve_net(self, name: str) -> Optional[str]:
        """Resolve either a canonical net name or a gate instance to a net."""
        if name in self.all_nets() or is_const(name):
            return name
        gate = self.gates.get(name)
        return gate.output if gate else None

    def driver(self, net: str) -> Optional[Gate]:
        name = self.drivers.get(net)
        return self.gates.get(name) if name else None


def is_const(name: Optional[str]) -> bool:
    return bool(name) and name.strip() in {CONST0, CONST1, "1'bx", "1'bz", "1", "0"}


def norm_const(name: str) -> str:
    s = name.strip()
    if s in {"0", "1'b0", "1’b0"}:
        return CONST0
    if s in {"1", "1'b1", "1’b1"}:
        return CONST1
    return s
