function netlist = resolveNetlist(file, baseFolder, workFolder, options)
%RESOLVENETLIST The netlist a run uses: FILE made absolute, a schematic converted.
%   A relative FILE is taken relative to BASEFOLDER (for a block, the folder
%   of its model file). An .asc schematic is turned into a netlist once with
%   LTspice (ltspice.schematicToNetlist) in WORKFOLDER/schematic, with the
%   local files it uses; the netlist is returned.
arguments
    file (1,1) string
    baseFolder (1,1) string
    workFolder (1,1) string
    options.Executable (1,1) string = ""
end
if ~isAbsolute(file) && strlength(baseFolder) > 0
    file = fullfile(baseFolder, file);
end
if ~isfile(file)
    error("ltspice:simulink:NetlistNotFound", "Netlist not found: %s.", file);
end
file = string(java.io.File(char(file)).getCanonicalPath());
[~, ~, extension] = fileparts(file);
if lower(extension) ~= ".asc"
    netlist = file;
    return
end
info = ltspice.schematicToNetlist(file, Executable=options.Executable, ...
    OutputDirectory=fullfile(workFolder, "schematic"));
netlist = info.netlist;
end

function answer = isAbsolute(path)
answer = startsWith(path, ["\\", "/"]) || ~isempty(regexp(path, '^[A-Za-z]:[\\/]', 'once'));
end
