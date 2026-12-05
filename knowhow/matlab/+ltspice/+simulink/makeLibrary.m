function file = makeLibrary(folder)
%MAKELIBRARY Build ltspice_lib.slx, a Simulink library with the LTspice block.
%   FILE = ltspice.simulink.makeLibrary(FOLDER) writes FOLDER/ltspice_lib.slx
%   holding one masked block, "LTspiceCircuit". Put FOLDER and knowhow/matlab
%   on the MATLAB path, then drag the block from the Library Browser or use
%   add_block("ltspice_lib/LTspiceCircuit", ...). Its mask asks for:
%
%     Netlist         netlist or .asc; relative to the model file's folder
%     Input names     e.g. {'control'}; each needs PWL FILE="${<name>_PWL}"
%     Output traces   e.g. {'V(out)'}
%     Sample time     [s]; inputs are held over it, outputs taken at its end
%     Max LTspice step, Timeout, Executable, Artifact folder ('' = tempdir)
%
%   See ltspice.simulink.sfunction for what the block does.
arguments
    folder (1,1) string
end
name = "ltspice_lib";
if ~isfolder(folder)
    mkdir(folder);
end
if bdIsLoaded(name)
    close_system(name, 0);
end
file = fullfile(folder, name + ".slx");
new_system(name, 'Library');
cleanup = onCleanup(@() closeIfLoaded(name));
block = name + "/LTspiceCircuit";  % letters only: the Library Browser icon file is named after it
add_block('simulink/User-Defined Functions/Level-2 MATLAB S-Function', char(block), ...
    'Position', [100 80 260 140]);
mask = Simulink.Mask.create(char(block));
mask.Type = 'LTspice Circuit';
mask.Description = ['An LTspice circuit run once per sample. Inputs are held for one sample ' ...
    'and drive the PWL sources named ${<input>_PWL}; outputs are the traces at the end of the sample. ' ...
    'The input feeds the output directly: put a Unit Delay in a feedback loop.'];
mask.Display = 'disp(''LTspice'')';
add(mask, 'netlist', 'Netlist (.cir/.net/.asc, relative to the model)', "'circuit.cir'");
add(mask, 'inputNames', 'Input names', "{'drive'}");
add(mask, 'outputTraces', 'Output traces', "{'V(out)'}");
add(mask, 'sampleTime', 'Sample time [s]', "1e-3");
add(mask, 'maxStep', 'Max LTspice step [s]', "inf");
add(mask, 'timeout', 'Timeout per run [s]', "300");
add(mask, 'executable', 'LTspice executable ('''' = find it)', "''");
add(mask, 'artifactFolder', 'Artifact folder ('''' = tempdir)', "''");
% Name the function and its parameters together: Simulink runs setup as
% soon as the function is named.
set_param(block, 'FunctionName', 'ltspice_sfun', 'Parameters', ...
    'netlist,inputNames,outputTraces,sampleTime,artifactFolder,maxStep,timeout,executable');
set_param(name, 'EnableLBRepository', 'on');
set_param(name, 'Creator', 'ltspice-mcp-addon', 'ModifiedByFormat', 'ltspice-mcp-addon');  % not the account name
save_system(name, char(file));
end

function add(mask, name, prompt, value)
mask.addParameter('Type', 'edit', 'Name', name, 'Prompt', prompt, 'Value', char(value), 'Evaluate', 'on');
end

function closeIfLoaded(name)
if bdIsLoaded(name)
    close_system(name, 0);
end
end
