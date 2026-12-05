function result = runWithSignals(netlistFile, options)
%RUNWITHSIGNALS Run LTspice once with MATLAB/Simulink signals as PWL sources.
%   RESULT = ltspice.simulink.runWithSignals(FILE, InputSignals=S) writes
%   each field of S to a PWL file, replaces the placeholder ${<field>_PWL}
%   in the netlist with that file's path, and runs LTspice once (open
%   loop). A field is an Nx2 [time_s, value] array or a scalar timeseries,
%   for example a signal logged by Simulink. Every placeholder in the
%   netlist needs a signal and every signal needs a placeholder.
%
%       V1 in 0 PWL FILE="${drive_PWL}"
%
%   FILE may be an .asc schematic; LTspice turns it into a netlist first.
%   Local .include/.lib files of FILE are staged with it. RESULT is the
%   ltspice.run result plus input_pwl; ltspice.simulink.toTimeseries turns
%   its traces back into timeseries.
arguments
    netlistFile (1,1) string {mustBeFile}
    options.InputSignals (1,1) struct = struct()
    options.Parameters (1,1) struct = struct()
    options.Executable (1,1) string = ""
    options.OutputDirectory (1,1) string = ""
    options.Timeout_s (1,1) double {mustBePositive} = 300
    options.DependenciesFrom (1,1) string = ""
end
folder = options.OutputDirectory;
if strlength(folder) == 0
    folder = string(tempname(tempdir));
end
if ~isfolder(folder)
    mkdir(folder);
end
netlistFile = ltspice.simulink.internal.resolveNetlist(netlistFile, "", folder, ...
    Executable=options.Executable);
source = options.DependenciesFrom;
if strlength(source) == 0
    source = netlistFile;
end

text = string(fileread(netlistFile));
tokens = regexp(char(text), '\$\{(\w+)_PWL\}', 'tokens');
wanted = unique(string(cellfun(@(c) c{1}, tokens, 'UniformOutput', false)));
given = string(fieldnames(options.InputSignals));
missing = setdiff(wanted, given);
if ~isempty(missing)
    error("ltspice:simulink:SignalMissing", ...
        "The netlist uses ${%s_PWL} but InputSignals has no field %s.", missing(1), missing(1));
end
unused = setdiff(given, wanted);
if ~isempty(unused)
    error("ltspice:simulink:SignalUnused", ...
        "InputSignals.%s has no ${%s_PWL} placeholder in the netlist.", unused(1), unused(1));
end

pwl = struct();
for k = 1:numel(given)
    name = given(k);
    samples = asSamples(options.InputSignals.(name), name);
    pwl.(name) = ltspice.writePwl(fullfile(folder, name + ".pwl"), samples(:, 1), samples(:, 2));
    text = replace(text, "${" + name + "_PWL}", replace(string(pwl.(name).path), "\", "/"));
end

staged = ltspice.simulink.internal.stageNetlist(text, source, folder, fileName(netlistFile));
result = ltspice.run(staged, Parameters=options.Parameters, ...
    Executable=options.Executable, OutputDirectory=folder, Timeout_s=options.Timeout_s);
result.schema = "ltspice_knowhow.simulink.run.v1";
result.input_pwl = pwl;
end

function samples = asSamples(value, name)
if isa(value, "timeseries")
    data = squeeze(value.Data);
    if ~isvector(data) || numel(data) ~= numel(value.Time)
        error("ltspice:simulink:SignalShape", ...
            "InputSignals.%s must be a scalar timeseries.", name);
    end
    samples = [double(value.Time(:)), double(data(:))];
elseif isnumeric(value) && size(value, 2) == 2
    samples = double(value);
else
    error("ltspice:simulink:SignalShape", ...
        "InputSignals.%s must be an Nx2 [time_s,value] array or a timeseries.", name);
end
if size(samples, 1) == 1
    samples = [samples; samples(1, 1) + eps(max(1, samples(1, 1))), samples(1, 2)];
end
end

function name = fileName(path)
[~, stem, extension] = fileparts(path);
name = stem + extension;
end
