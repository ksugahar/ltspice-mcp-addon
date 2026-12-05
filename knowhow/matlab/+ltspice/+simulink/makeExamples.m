function files = makeExamples(folder)
%MAKEEXAMPLES Build the example: an RC plant in LTspice under P control.
%   FILES = ltspice.simulink.makeExamples(FOLDER) writes to FOLDER
%
%     rc_plant.cir             R = 1k, C = 1u, driven by PWL FILE="${control_PWL}"
%     ltspice_lib.slx          the block library (ltspice.simulink.makeLibrary)
%     ltspice_rc_control.slx   reference 1 V -> error -> gain 2 -> LTspice
%                              block -> V(out), fed back through a Unit Delay;
%                              1 ms samples, 10 steps; V(out) logged as vout
%
%   The block names rc_plant.cir relative to the model, so the folder can
%   be moved. To run: addpath knowhow/matlab and FOLDER, open the model,
%   press Run (each sample starts LTspice once, about 2 s).
arguments
    folder (1,1) string
end
if ~isfolder(folder)
    mkdir(folder);
end
plant = fullfile(folder, "rc_plant.cir");
lines = ["* RC plant for ltspice_rc_control.slx", ...
    "V1 in 0 PWL FILE=""${control_PWL}""", "R1 in out 1k", "C1 out 0 1u", ...
    ".tran 0 1m 0 5u", ".save V(in) V(out)", ".end"];
handle = fopen(plant,'w','n','UTF-8');
fprintf(handle, '%s\n', lines);
fclose(handle);

library = ltspice.simulink.makeLibrary(folder);
oldPath = addpath(folder);
restorePath = onCleanup(@() path(oldPath));
load_system(library);

name = "ltspice_rc_control";
if bdIsLoaded(name)
    close_system(name, 0);
end
new_system(name);
closeModel = onCleanup(@() closeIfLoaded(name));
add_block("simulink/Sources/Constant", name + "/Reference", Value="1", Position=[30 85 70 115]);
add_block("simulink/Math Operations/Sum", name + "/Error", Inputs="+-", Position=[110 90 130 110]);
add_block("simulink/Math Operations/Gain", name + "/Controller", Gain="2", Position=[160 85 200 115]);
add_block("ltspice_lib/LTspiceCircuit", name + "/RC plant", Position=[240 75 380 125]);
set_param(name + "/RC plant", netlist="'rc_plant.cir'", inputNames="{'control'}", ...
    outputTraces="{'V(out)'}", sampleTime="1e-3", maxStep="1e-5", timeout="60");
add_block("simulink/Discrete/Unit Delay", name + "/Delay", SampleTime="1e-3", ...
    Orientation="left", Position=[240 170 280 200]);
add_block("simulink/Sinks/To Workspace", name + "/Log", VariableName="vout", ...
    SaveFormat="Array", Position=[440 140 500 170]);
add_block("simulink/Sinks/Scope", name + "/Scope", Position=[440 80 470 120]);
add_line(name, "Reference/1", "Error/1");
add_line(name, "Error/1", "Controller/1");
add_line(name, "Controller/1", "RC plant/1");
add_line(name, "RC plant/1", "Scope/1");
add_line(name, "RC plant/1", "Log/1", "autorouting", "on");
add_line(name, "RC plant/1", "Delay/1", "autorouting", "on");
add_line(name, "Delay/1", "Error/2", "autorouting", "on");
set_param(name, StopTime="0.009", Solver="FixedStepDiscrete", FixedStep="1e-3");
set_param(name, 'Creator', 'ltspice-mcp-addon', 'ModifiedByFormat', 'ltspice-mcp-addon');  % not the account name
model = fullfile(folder, name + ".slx");
save_system(name, char(model));
close_system(name, 0);
close_system("ltspice_lib", 0);
files = [plant; library; model];
end

function closeIfLoaded(name)
if bdIsLoaded(name)
    close_system(name, 0);
end
end
