function tests = test_spicelib_asc_editor
% Guards: ltspice.AscEditor follows spicelib 1.6.4 AscEditor on the same
% schematic: values, parameters, SpiceLine sub-parameters, instructions,
% recorded updates (names, values, UpdateType), hierarchical "X1:R2" edits,
% scale/set_element_model and the saved text. Expected values were produced
% by running spicelib 1.6.4 on these fixtures; spicelib is not needed here.
% Assumes: fixtures ltspice_asc_top.asc (V1, block X1, R9), the block
% ltspice_asc_div.asy/.asc (R1, R2 divider) and ltspice_asc_utf16.asc
% (UTF-16LE, no BOM). Node and live checks need LTspice 26 installed.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
t.TestData.Fixtures = fullfile(fileparts(mfilename('fullpath')), "fixtures");
end

function teardownOnce(t), path(t.TestData.OldPath); end

function setup(t)
work = string(tempname("C:/temp"));
mkdir(work);
for name = ["ltspice_asc_top.asc","ltspice_asc_div.asc","ltspice_asc_div.asy","ltspice_asc_utf16.asc"]
    copyfile(fullfile(t.TestData.Fixtures,name), fullfile(work,name));
end
t.TestData.Work = work;
t.TestData.Top = fullfile(work,"ltspice_asc_top.asc");
end

function teardown(t)
if isfolder(t.TestData.Work), rmdir(t.TestData.Work,'s'); end
end

function testReadersMatchSpicelib(t)
e = ltspice.AscEditor(t.TestData.Top);
verifyEqual(t, e.get_components(), ["V1";"X1";"R9"]);
verifyEqual(t, e.get_components("RV"), ["V1";"R9"]);
verifyEqual(t, e.get_component_value("R9"), "2.2k");
verifyError(t, @() e.get_component_value("X1"), "ltspice:ValueNotFound");
p = e.get_component_parameters("R9");
verifyEqual(t, p.Value, "2.2k"); verifyEqual(t, p.SpiceLine, "tc=0.001 pwr=0.25");
verifyEqual(t, p.tc, 0.001); verifyEqual(t, p.pwr, 0.25);
d = e.get_component_parameters("R9", true);
verifyEqual(t, d.SpiceLine, struct('tc',0.001,'pwr',0.25));
verifyEqual(t, e.get_component_floatvalue("R9"), 2200);
verifyEqual(t, e.get_component_attribute("R9","SpiceLine"), "tc=0.001 pwr=0.25");
verifyError(t, @() e.get_component_attribute("R9","Nope"), "ltspice:AttributeNotFound");
[position, rotation] = e.get_component_position("R9");
verifyEqual(t, position, [208 0]); verifyEqual(t, rotation, "R0");
verifyEqual(t, e.get_all_parameter_names(), ["GAIN";"VIN"]);
verifyEqual(t, e.get_parameter("vin"), "10"); verifyEqual(t, e.get_parameter("GAIN"), "2");
verifyError(t, @() e.get_parameter("nope"), "ltspice:ParameterNotFound");
verifyEqual(t, e.begin_update(), "Inform");
verifyFalse(t, e.updated()); verifyFalse(t, e.was_modified);
verifyTrue(t, e.editor == e); verifyEqual(t, e.circuit_file, t.TestData.Top);
c = e.get_component("R9");
verifyEqual(t, c.symbol, "res"); verifyEqual(t, c.attributes.SpiceLine, "tc=0.001 pwr=0.25");
end

function testEditSequenceMatchesSpicelib(t)
% Same calls as the spicelib probe; the recorded updates and the saved
% text below are spicelib's own output for this sequence.
e = ltspice.AscEditor(t.TestData.Top);
e.set_component_value("R9", 4700);
verifyEqual(t, e.get_component_value("R9"), "4.7k");
e.set_component_value("V1", "12");
verifyError(t, @() e.set_component_value("X1","foo"), "ltspice:ValueNotFound");
e.set_parameter("vin", 5); e.set_parameter("newp", 1e-6);
e.set_component_parameters("R9", "tc",0.002, "Value","3k", "newk","7", "pwr",[]);
p = e.get_component_parameters("R9");
verifyEqual(t, p.tc, "2m"); verifyEqual(t, p.newk, 7); verifyEqual(t, p.Value, "3k");
verifyEqual(t, e.get_component_attribute("R9","SpiceLine"), "tc=2m newk=7");
e.add_instruction(".tran 1m"); e.add_instruction(".tran 2m");
verifyError(t, @() e.add_instruction(".param zz=1"), "ltspice:UseSetParameter");
verifyTrue(t, e.remove_instruction(".op"));
verifyFalse(t, e.remove_instruction(".nothing"));
verifyTrue(t, e.remove_Xinstruction("\.tran"));
e.add_instruction(".op");
e.remove_component("R9");
verifyEqual(t, e.get_components(), ["V1";"X1"]);
u = e.NetlistUpdates;
expected = [ ...
    "R9","4.7k","UpdateComponentValue"; "V1","12","UpdateComponentValue"; ...
    "vin","5","UpdateParameter"; "newp","1e-06","AddParameter"; ...
    "R9:tc","2m","UpdateComponentParameter"; "R9:Value","3k","UpdateComponentParameter"; ...
    "R9:newk","7","AddComponentParameter"; "R9:pwr","","DeleteComponentParameter"; ...
    "INSTRUCTION",".tran 1m","AddInstruction"; "INSTRUCTION",".tran 1m","DeleteInstruction"; ...
    "INSTRUCTION",".tran 2m","AddInstruction"; "INSTRUCTION",".op","DeleteInstruction"; ...
    "INSTRUCTION",".tran 2m","DeleteInstruction"; "INSTRUCTION",".op","AddInstruction"; ...
    "R9","","DeleteComponent"];
verifyEqual(t, [[u.Name]',[u.Value]',[u.Type]'], expected);
verifyTrue(t, e.updated()); verifyTrue(t, e.was_modified);
e.set_element_model("V1", "battery");
e.scale(10, -5, 2, 0.5);
saved = fullfile(t.TestData.Work, "saved.asc");
e.save_netlist(saved);
spicelibText = [ ...
    "Version 4"; "SHEET 1 880 680"; "WIRE 10 3 202 3"; "FLAG 10 43 0"; "FLAG 458 3 out"; "FLAG 458 43 0"; ...
    "SYMBOL battery 10 -5 R0"; "WINDOW 123 0 0 Left 0"; "SYMATTR InstName V1"; "SYMATTR Value 12"; ...
    "SYMBOL ltspice_asc_div 202 3 R0"; "SYMATTR InstName X1"; ...
    "TEXT 10 87 Left 2 !.param vin=5 gain=2"; "TEXT 10 99 Left 2 ;note .tran 1m"; ...
    "TEXT 10 111 Left 2 !.param newp=1u"; "TEXT 10 123 Left 2 !.op"; ...
    "LINE Normal 810 -5 970 -5 2"; "RECTANGLE Normal 810 15 970 35"; ""];
verifyEqual(t, splitlines(string(fileread(saved))), spicelibText);
verifyError(t, @() e.save_netlist(fullfile(t.TestData.Work,"x.net")), "ltspice:UseCreateNetlist");
verifyTrue(t, e.reset_netlist());
verifyEmpty(t, e.NetlistUpdates); verifyFalse(t, e.updated());
verifyEqual(t, e.get_component_value("R9"), "2.2k");
end

function testHierarchyEditsBlockAndSavesIt(t)
e = ltspice.AscEditor(t.TestData.Top);
verifyEqual(t, e.get_component_value("X1:R2"), "1k");
e.set_component_value("X1:R2", "3k");
verifyEqual(t, e.get_component_value("X1:R2"), "3k");
sub = e.get_subcircuit("X1");
verifyClass(t, sub, "ltspice.AscEditor");
verifyEqual(t, sub.circuit_file, fullfile(t.TestData.Work,"ltspice_asc_div.asc"));
% spicelib records the block edit on the block's editor, not on the parent.
verifyEqual(t, [sub.NetlistUpdates.Name, sub.NetlistUpdates.Value, sub.NetlistUpdates.Type], ["R2","3k","UpdateComponentValue"]);
verifyEmpty(t, e.NetlistUpdates);
verifyTrue(t, e.get_subcircuit_named("ltspice_asc_div") == sub);
verifyError(t, @() e.get_subcircuit("R9"), "ltspice:SubcircuitNotFound");
verifyError(t, @() e.get_subcircuit_named("nope"), "ltspice:SubcircuitNotFound");
e.set_component_position("X1:R1", [32 0], "M0");
[position, rotation] = e.get_component_position("X1:R1");
verifyEqual(t, position, [32 0]); verifyEqual(t, rotation, "M0");
e.remove_component("X1:R1");
verifyEqual(t, sub.get_components(), "R2");
verifyEqual(t, sub.NetlistUpdates(end).Name, "X1:R1");
% Saving the parent writes the edited block to its own file, as spicelib does.
e.save_netlist(t.TestData.Top);
block = ltspice.AscEditor(fullfile(t.TestData.Work,"ltspice_asc_div.asc"));
verifyEqual(t, block.get_components(), "R2");
verifyEqual(t, block.get_component_value("R2"), "3k");
end

function testNumbersFormattedAsSpicelib(t)
e = ltspice.AscEditor(t.TestData.Top);
values = {0,4700,1e-6,2.2e-12,1.5e6,3e9,1e15,-0.0047,123.456,1234567,1e-16,7};
expected = ["0","4.7k","1u","2.2p","1.5Meg","3g","1.000000E+15","-4.7m","123.456","1.23457Meg","1.000000E-16","7"];
for k = 1:numel(values)
    e.set_component_value("R9", values{k});
    verifyEqual(t, e.get_component_value("R9"), expected(k));
end
texts = ["2.2k","1Meg","10u","3.3n","47","1.5e3","4.7kOhm","100mil"];
numbers = [2200,1e6,1e-5,3.3e-9,47,1500,4700,2.54e-3]; % mil as LTspice reads it; spicelib gives 0.1
for k = 1:numel(texts)
    e.set_component_value("R9", texts(k));
    verifyEqual(t, e.get_component_floatvalue("R9"), numbers(k), RelTol=1e-12);
end
end

function testComponentsPositionsAndDrawing(t)
e = ltspice.AscEditor(t.TestData.Top);
e.add_component("cap", "C5", [400 200], "R90", "10n", struct('SpiceLine',"V=50"));
verifyEqual(t, e.get_components(), ["V1";"X1";"R9";"C5"]);
verifyEqual(t, e.get_component_value("C5"), "10n");
verifyEqual(t, e.get_component_parameters("C5").V, 50);
verifyError(t, @() e.add_component("cap","C5",[0 0]), "ltspice:DuplicateComponent");
verifyError(t, @() e.add_component("cap","",[0 0]), "ltspice:EmptyReference");
e.set_component_position("R9", [100 50]);
[position, rotation] = e.get_component_position("R9");
verifyEqual(t, position, [100 50]); verifyEqual(t, rotation, "R0");
verifyError(t, @() e.set_component_position("R9",[0 0],"R45"), "ltspice:Rotation");
e.set_component_attribute("R9", "SpiceLine2", "m=2");
verifyEqual(t, e.get_component_parameters("R9").m, 2);
% The last component keeps the TEXT lines after it when removed.
e.remove_component("C5");
verifyEqual(t, e.get_parameter("vin"), "10");
e.scale(0, 0, 1, 1, @(v) round(v)+1);
[position, ~] = e.get_component_position("R9");
verifyEqual(t, position, [101 51]);
other = ltspice.AscEditor(t.TestData.Top);
other.copy_from(e);
verifyEqual(t, other.Text, e.Text); verifyEqual(t, other.NetlistUpdates, e.NetlistUpdates);
end

function testParametersAndInstructionsAddedAtTextSpace(t)
e = ltspice.AscEditor(t.TestData.Top);
e.set_parameters("vin", 3, "extra", "{gain*2}");
verifyEqual(t, e.get_parameter("vin"), "3");
% spicelib 1.6.4 cannot read this one back: it takes ".param" itself as a
% parameter named "param" whose value is "extra", and loses "extra".
verifyEqual(t, e.get_parameter("extra"), "{gain*2}");
verifyEqual(t, e.get_all_parameter_names(), ["EXTRA";"GAIN";"VIN"]);
% spicelib puts new text at (min x, max y + 24) of the drawing.
verifyTrue(t, contains(e.Text, "TEXT 0 232 Left 2 !.param extra={gain*2}"));
e.set_component_values("R9", "1k", "V1", 9);
verifyEqual(t, e.get_component_value("V1"), "9");
e.set_component_values(struct('R9', 330));
verifyEqual(t, e.get_component_value("R9"), "330");
e.add_instructions(".tran 5m", ".save V(out)");
verifyTrue(t, contains(e.Text, "!.tran 5m")); verifyTrue(t, contains(e.Text, "!.save V(out)"));
end

function testEncodingAndPathsKept(t)
path = fullfile(t.TestData.Work, "ltspice_asc_utf16.asc");
e = ltspice.AscEditor(path);
verifyEqual(t, e.Encoding, "UTF-16LE");
verifyEqual(t, e.get_component_value("R1"), "4.7k");
e.set_component_value("R1", 1.5e3);
e.save_netlist(path);
f = fopen(path); bytes = fread(f, inf, '*uint8')'; fclose(f);
text = native2unicode(bytes, 'UTF-16LE');
verifyTrue(t, contains(text, "SYMATTR Value 1.5k"));
verifyTrue(t, contains(text, ";Widerstand " + char(181) + char(937)));
verifyEqual(t, bytes(2), uint8(0));
verifyWarning(t, @() e.set_custom_library_paths(t.TestData.Work, fullfile(t.TestData.Work,"missing")), "ltspice:LibraryPath");
verifyEqual(t, e.custom_lib_paths, string(t.TestData.Work));
e.prepare_for_simulator("ltspice.LTspice");
verifyClass(t, e.simulator_lib_paths, "string");
verifyError(t, @() e.prepare_for_simulator([]), "ltspice:SimulatorRequired");
verifyFalse(t, e.is_read_only());
verifyClass(t, e.symbol_cache, "containers.Map");
end

function testNodesFromLTspiceNetlist(t)
assumeTrue(t, ltspice.LTspice.isAvailable(), "LTspice is not installed.");
e = ltspice.AscEditor(t.TestData.Top);
verifyEqual(t, e.get_component_nodes("X1:R2"), ["OUT";"0"]);
verifyEqual(t, e.get_component_nodes("R9"), ["out";"0"]);
end

function testEditedHierarchySimulates(t)
% V1=10 V into R1=1k and R2 in the block, R9=2.2k loading out:
% Vout = 10*Rp/(1k+Rp), Rp = R2||R9. Editing X1:R2 to 3k gives 5.5932 V.
assumeTrue(t, ltspice.LTspice.isAvailable(), "LTspice is not installed.");
e = ltspice.AscEditor(t.TestData.Top);
e.set_component_value("X1:R2", "3k");
verifyTrue(t, e.remove_instruction(".op"));
e.add_instruction(".tran 1m");
e.save_netlist(t.TestData.Top);
result = ltspice.run(t.TestData.Top, OutputDirectory=fullfile(t.TestData.Work,"run"));
vout = ltspice.RawRead(result.raw_file).getTrace("V(out)");
rp = 1/(1/3000 + 1/2200);
verifyEqual(t, vout(end), 10*rp/(1000+rp), RelTol=1e-6);
end
