function staged = stageNetlist(text, sourceNetlist, folder, name)
%STAGENETLIST Write netlist TEXT as FOLDER/NAME with the local files it needs.
%   Every local .include/.lib file of SOURCENETLIST (one in its folder or
%   below) is copied to the same relative place in FOLDER, so the staged
%   copy finds them as the source did. Bare library names that LTspice finds
%   in its own library are left to LTspice.
arguments
    text (1,1) string
    sourceNetlist (1,1) string {mustBeFile}
    folder (1,1) string
    name (1,1) string
end
if ~isfolder(folder)
    mkdir(folder);
end
manifest = ltspice.collectDependencies(sourceNetlist);
root = string(java.io.File(char(fileparts(manifest.root))).getCanonicalPath());
for path = manifest.local_files(:)'
    if path == manifest.root
        continue
    end
    relative = extractAfter(path, strlength(root) + 1);
    destination = fullfile(folder, relative);
    destinationFolder = fileparts(destination);
    if ~isfolder(destinationFolder)
        mkdir(destinationFolder);
    end
    if canonical(path) ~= canonical(destination)
        copyfile(path, destination);
    end
end
staged = fullfile(folder, name);
handle = fopen(staged,'w','n','UTF-8');
if handle < 0
    error("ltspice:simulink:Write", "Could not write %s.", staged);
end
cleanup = onCleanup(@() fclose(handle));
fprintf(handle, '%s', text);
clear cleanup
end

function path = canonical(path)
path = string(java.io.File(char(path)).getCanonicalPath());
end
