function tests = test_ltspice_state_contract
% State extraction contracts that do not require the LTspice executable.
tests = functiontests(localfunctions);
end
function setupOnce(t)
t.TestData.OldPath=path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
end
function teardownOnce(t)
path(t.TestData.OldPath);
end
function setup(t)
t.TestData.Folder=string(tempname("C:/temp"));mkdir(t.TestData.Folder);
end
function teardown(t)
rmdir(t.TestData.Folder,'s');
end
function testMissingInternalState(t)
p=netlist(t,["State contract","X1 in 0 dynamic",".subckt dynamic a b", ...
    "L1 a m 1m","R1 m b 1",".ends",".end"]);
verifyError(t,@()ltspice.extractTransientState(raw(),NetlistFile=p), ...
    "ltspice:MissingSubcircuitState");
end
function testStatelessSubcircuit(t)
p=netlist(t,["State contract","X1 in 0 passive params: R=1k", ...
    ".subckt passive a b params: R=1k","R1 a b {R}",".ends",".end"]);
s=ltspice.extractTransientState(raw(),NetlistFile=p);
verifyEmpty(t,s.inductor_names);
end
function testUnsupportedChildDominatesParentCapacitor(t)
p=netlist(t,["State contract","X1 in 0 outer",".subckt outer a b", ...
    "C1 a b 1u","X2 a b inner",".ends",".subckt inner a b", ...
    "D1 a b DM",".model DM D(Cjo=1p)",".ends",".end"]);
verifyError(t,@()ltspice.extractTransientState(raw(),NetlistFile=p), ...
    "ltspice:UnsupportedSubcircuitState");
end
function testHierarchicalInductorNamesSurviveInjection(t)
d=struct("names",["time","V(in)","I(X1:L1)"], ...
    "values",[0,0,0;1e-3,1,2],"step_ranges",[1,2]);
s=ltspice.extractTransientState(d);
p=netlist(t,["State contract","L1 in 0 1m",".end"]);
destination=fullfile(t.TestData.Folder,"state.cir");
ltspice.applyTransientState(p,s,destination,Duration_s=1e-3);
verifyTrue(t,contains(string(fileread(destination)),".ic I(X1:L1)=2"));
end
function d=raw()
d=struct("names",["time","V(in)"],"values",[0,0;1e-3,1],"step_ranges",[1,2]);
end
function p=netlist(t,lines)
p=fullfile(t.TestData.Folder,"source.cir");
fid=fopen(p,'w');cleanup=onCleanup(@()fclose(fid));
fprintf(fid,'%s\n',lines);
end
function testMissingTopLevelState(t)
p=netlist(t,["State contract","V1 in 0 1","L1 in out 1m","C1 out 0 1u","R1 out 0 1k",".save V(out)",".end"]);
d=saved(["V(out)"]);
verifyError(t,@()ltspice.extractTransientState(d,NetlistFile=p),"ltspice:MissingTransientState");
d=saved(["V(in)","I(L1)"]);
verifyError(t,@()ltspice.extractTransientState(d,NetlistFile=p),"ltspice:MissingTransientState");
s=ltspice.extractTransientState(saved(["V(out)","I(L1)"]),NetlistFile=p);
verifyEqual(t,s.inductor_names,"L1");
end
function testEveryStateOfASubcircuitIsNeeded(t)
% Names as LTspice 26 writes them: V(x1:x2:k), I(x1:x2:L2); ports carry the outer name.
p=netlist(t,["State contract","X1 in o","+ outer k = 2","RL o 0 1", ...
    ".subckt outer a b params: k=1","L1 a m 1m","X2 m b inner",".ends", ...
    ".subckt inner a b","L2 a k 1m","C1 k b 1u","R1 k b 10",".ends",".end"]);
all=["V(in)","V(o)","I(x1:L1)","V(x1:x2:k)","I(x1:x2:L2)"];
s=ltspice.extractTransientState(saved(all),NetlistFile=p);
verifyEqual(t,s.inductor_names,["x1:L1";"x1:x2:L2"]);
for k=2:5
 verifyError(t,@()ltspice.extractTransientState(saved(all([1:k-1,k+1:end])),NetlistFile=p), ...
     "ltspice:MissingSubcircuitState");
end
end
function d=saved(names)
d=struct("names",["time",names],"values",[0,zeros(1,numel(names));1e-3,ones(1,numel(names))],"step_ranges",[1,2]);
end
