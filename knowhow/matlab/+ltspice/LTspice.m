classdef LTspice
    %LTSPICE Simulator discovery and execution, spicelib LTspice compatible.
    %   ltspice.LTspice.run(NETLIST, Switches=..., Timeout=..., ExeLog=...)
    %   runs LTspice in place (the RAW and log land beside NETLIST) and
    %   returns the exit code. createNetlist converts a schematic in place.
    %   createFrom chooses the executable used by every later call.
    properties (Constant)
        % Command-line switches LTspice accepts, as spicelib lists them:
        % key = switch name, value = arguments ("<path>" is replaced).
        ltspice_args = dictionary( ...
            ["-alt","-ascii","-big","-encrypt","-fastaccess","-FixUpSchematicFonts","-FixUpSymbolFonts", ...
             "-ini","-I","-max","-netlist","-norm","-PCBnetlist","-SOI","-sync"], ...
            {"-alt","-ascii","-big","-encrypt","-FastAccess","-FixUpSchematicFonts","-FixUpSymbolFonts", ...
             ["-ini","<path>"],"-I<path>","-max","-netlist","-norm","-PCBnetlist","-SOI","-sync"})
        raw_extension = ".raw"
    end
    properties (Constant, Access=private)
        DefaultRunSwitches = ["-Run","-b"]
        DefaultLibraryPaths = ["~/AppData/Local/LTspice/lib","~/Documents/LTspiceXVII/lib/", ...
            "~/Documents/LTspice/lib/","~/My Documents/LTspiceXVII/lib/","~/My Documents/LTspice/lib/", ...
            "~/Local Settings/Application Data/LTspice/lib"]
    end
    methods (Static)
        function exe=spice_exe()
            % Executable in use: the one set by createFrom, else the installed one ("" if none).
            exe=ltspice.LTspice.state();
            if strlength(exe)==0
                try, exe=ltspice.findExecutable(); catch, exe=""; end
            end
        end
        function name=process_name()
            exe=ltspice.LTspice.spice_exe();
            if strlength(exe)==0, name=""; else, name=ltspice.LTspice.guessProcessName(exe); end
        end
        function answer=isAvailable()
            exe=ltspice.LTspice.spice_exe(); answer=strlength(exe)>0&&isfile(exe);
        end
        function code=run(netlistFile,varargin)
            % Run in place; returns the LTspice exit code (no error for a nonzero code).
            o=localOptions(varargin);
            exe=ltspice.LTspice.requireExecutable();
            process=ltspice.internal.LTspiceProcess.start(exe,localAbsolute(netlistFile),Switches=o.Switches,ExeLog=o.ExeLog);
            if ~process.wait(o.Timeout)
                process.kill();
                error("ltspice:Timeout","LTspice exceeded the timeout of %g s; its process tree was terminated.",o.Timeout);
            end
            process.output(); code=process.exitCode();
        end
        function path=createNetlist(circuitFile,varargin)
            % Convert a schematic to a netlist beside it; returns the netlist path.
            o=localOptions(varargin);
            circuitFile=localAbsolute(circuitFile);
            [folder,stem,extension]=fileparts(circuitFile);
            if lower(extension)~=".asc", error("ltspice:SchematicRequired","createNetlist needs an .asc schematic: %s",circuitFile); end
            exe=ltspice.LTspice.requireExecutable();
            path=fullfile(folder,stem+".net"); if isfile(path), delete(path); end
            process=ltspice.internal.LTspiceProcess.start(exe,circuitFile,Mode="netlist",Switches=o.Switches,ExeLog=o.ExeLog);
            if ~process.wait(o.Timeout)
                process.kill();
                error("ltspice:Timeout","LTspice netlist conversion exceeded %g s; its process tree was terminated.",o.Timeout);
            end
            process.output();
            if ~isfile(path), error("ltspice:SchematicConversion","LTspice did not create a netlist from %s.",circuitFile); end
        end
        function paths=getDefaultLibraryPaths()
            paths=strings(0,1);
            for p=ltspice.LTspice.DefaultLibraryPaths
                expanded=ltspice.LTspice.expandAndCheckLocalDir(p);
                if strlength(expanded)>0, paths(end+1,1)=expanded; end %#ok<AGROW>
            end
        end
        function answer=usingMacosNativeSim()
            answer=ismac && ~contains(lower(ltspice.LTspice.spice_exe()),"wine");
        end
        function simulator=createFrom(path,processName)
            % Use PATH as the LTspice executable for later calls (spicelib create_from).
            path=string(path);
            if ~isfile(path), error("ltspice:ExecutableNotFound","LTspice executable does not exist: %s",path); end
            ltspice.LTspice.state(path);
            if nargin<2||strlength(string(processName))==0, processName=ltspice.LTspice.guessProcessName(path); end
            simulator=struct('executable',path,'process_name',string(processName));
        end
        function path=expandAndCheckLocalDir(path,~)
            % Expand a leading ~ to the user's home; "" when the folder does not exist.
            path=string(path);
            if startsWith(path,"~")
                if ispc, home=string(getenv("USERPROFILE")); else, home=string(getenv("HOME")); end
                path=home+extractAfter(path,1);
            end
            path=replace(path,"\","/");
            if ~isfolder(path), path=""; end
        end
        function name=guessProcessName(executable)
            [~,name,extension]=fileparts(string(executable)); name=name+extension;
        end
        function switches=validSwitch(switchName,path)
            % LTspice arguments for one switch; -Run and -b are always set and give nothing.
            if nargin<2, path=""; end
            if ltspice.LTspice.usingMacosNativeSim()
                error("ltspice:InvalidSwitch","macOS native LTspice does not support command line switches.");
            end
            switches=strings(1,0);
            name=strtrim(string(switchName));
            if ismissing(name)||strlength(name)==0, return, end
            if ~startsWith(name,"-"), name="-"+name; end
            if any(name==ltspice.LTspice.DefaultRunSwitches), return, end
            args=ltspice.LTspice.ltspice_args;
            if ~isKey(args,name), error("ltspice:InvalidSwitch","Invalid switch '%s'.",name); end
            switches=replace(args{name},"<path>",string(path));
        end
        % spicelib spelling aliases.
        function answer=is_available(), answer=ltspice.LTspice.isAvailable(); end
        function path=create_netlist(varargin), path=ltspice.LTspice.createNetlist(varargin{:}); end
        function paths=get_default_library_paths(), paths=ltspice.LTspice.getDefaultLibraryPaths(); end
        function answer=using_macos_native_sim(), answer=ltspice.LTspice.usingMacosNativeSim(); end
        function simulator=create_from(varargin), simulator=ltspice.LTspice.createFrom(varargin{:}); end
        function path=expand_and_check_local_dir(varargin), path=ltspice.LTspice.expandAndCheckLocalDir(varargin{:}); end
        function name=guess_process_name(varargin), name=ltspice.LTspice.guessProcessName(varargin{:}); end
        function switches=valid_switch(varargin), switches=ltspice.LTspice.validSwitch(varargin{:}); end
    end
    methods (Static, Access=private)
        function exe=state(newValue)
            persistent executable
            if isempty(executable), executable=""; end
            if nargin>0, executable=string(newValue); end
            exe=executable;
        end
        function exe=requireExecutable()
            exe=ltspice.LTspice.spice_exe();
            if strlength(exe)==0||~isfile(exe), error("ltspice:ExecutableNotFound","Simulator executable not found."); end
        end
    end
end

function o=localOptions(args)
% Accepts spicelib's positional (switches, timeout) and name-value pairs,
% with both MATLAB and spicelib names. stdout, stderr and cwd are accepted
% and ignored: console output goes to ExeLog or is discarded.
o=struct('Switches',strings(1,0),'Timeout',Inf,'ExeLog',false);
k=1; positional=["Switches","Timeout"]; p=1;
names=lower(["Switches","cmd_line_switches","Timeout","ExeLog","exe_log","stdout","stderr","cwd"]);
while k<=numel(args)
    a=args{k};
    if (ischar(a)||(isstring(a)&&isscalar(a))) && any(lower(string(a))==names) && k<numel(args)
        name=lower(string(a)); value=args{k+1}; k=k+2;
        switch name
            case {"switches","cmd_line_switches"}, o.Switches=localSwitches(value);
            case "timeout", o.Timeout=localTimeout(value);
            case {"exelog","exe_log"}, o.ExeLog=logical(value);
        end
    else
        if p>numel(positional), error("ltspice:Arguments","Too many positional arguments."); end
        if positional(p)=="Switches", o.Switches=localSwitches(a); else, o.Timeout=localTimeout(a); end
        p=p+1; k=k+1;
    end
end
end
function s=localSwitches(v)
if isempty(v), s=strings(1,0); elseif iscell(v), s=string(v); else, s=string(v); end
s=reshape(s,1,[]);
end
function t=localTimeout(v)
if isempty(v), t=Inf; else, t=double(v); end
end
function path=localAbsolute(path)
path=string(path);
if ~isfile(path), error("ltspice:FileNotFound","File not found: %s",path); end
path=string(java.io.File(char(path)).getCanonicalPath());
end
