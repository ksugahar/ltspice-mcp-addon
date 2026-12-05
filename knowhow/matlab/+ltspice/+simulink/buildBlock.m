function blockPath = buildBlock(modelName, options)
%BUILDBLOCK Add an LTspice circuit block to a Simulink model.
%   PATH = ltspice.simulink.buildBlock(MODEL, Netlist=FILE,
%   InputNames=["drive1";"drive2"], OutputTraces=["V(out1)";"V(out2)"],
%   SampleTime_s=1e-3) adds a Level-2 MATLAB S-Function block that runs
%   FILE through ltspice_sfun. Each input name needs a PWL source with
%   FILE="${<name>_PWL}" in the netlist; the block input is a vector in
%   InputNames order and the output a vector in OutputTraces order. Inputs
%   are held for one sample; outputs are the traces at the end of it.
arguments
    modelName (1,1) string
    options.Netlist (1,1) string {mustBeFile}
    options.InputNames (:,1) string
    options.OutputTraces (:,1) string
    options.SampleTime_s (1,1) double {mustBePositive} = 1e-3
    options.MaxStep_s (1,1) double {mustBePositive} = inf
    options.Timeout_s (1,1) double {mustBePositive} = 300
    options.Executable (1,1) string = ""
    options.RootDirectory (1,1) string = string(tempname(tempdir))
    options.BlockName (1,1) string = "LTspice Circuit"
    options.Save (1,1) logical = false
end
if isempty(options.InputNames) || any(strlength(options.InputNames) == 0)
    error("ltspice:simulink:InputNames", "InputNames is required.");
end
if isempty(options.OutputTraces) || any(strlength(options.OutputTraces) == 0)
    error("ltspice:simulink:OutputTraces", "OutputTraces is required.");
end
if ~bdIsLoaded(modelName)
    new_system(modelName);
end
netlist = string(java.io.File(char(options.Netlist)).getCanonicalPath());
blockPath = modelName + "/" + options.BlockName;
parameters = sprintf('%s,%s,%s,%.17g,%s,%.17g,%.17g,%s', quoted(netlist), ...
    cellLiteral(options.InputNames), cellLiteral(options.OutputTraces), options.SampleTime_s, ...
    quoted(options.RootDirectory), options.MaxStep_s, options.Timeout_s, quoted(options.Executable));
add_block('simulink/User-Defined Functions/Level-2 MATLAB S-Function', char(blockPath), ...
    'FunctionName', 'ltspice_sfun', 'Parameters', parameters);
if options.Save
    save_system(modelName);
end
end

function text = quoted(value)
text = "'" + replace(string(value), "'", "''") + "'";
end

function text = cellLiteral(values)
text = "{" + join(arrayfun(@quoted, values(:)'), ",") + "}";
end
