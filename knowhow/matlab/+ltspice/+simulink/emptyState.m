function state = emptyState()
%EMPTYSTATE Transient state at t = 0 with no stored energy.
%   Interval runs start with all node voltages and inductor currents at
%   zero (.tran ... uic), not from an operating point.
state = struct("schema", "ltspice.transient_state.v1", "time_s", 0, ...
    "node_names", strings(0, 1), "node_voltages_V", zeros(0, 1), ...
    "inductor_names", strings(0, 1), "inductor_currents_A", zeros(0, 1));
end
