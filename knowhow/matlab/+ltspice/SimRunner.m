classdef SimRunner < handle
    %SIMRUNNER Run LTspice simulations, spicelib SimRunner compatible.
    %   R = ltspice.SimRunner(OutputFolder=..., ParallelSims=4, Timeout=600)
    %   T = R.run(NETLIST) starts a run in the background and returns its
    %   ltspice.RunTask; NETLIST is a file or an editor (SpiceEditor,
    %   AscEditor). R.run_now(NETLIST) runs in place of waiting and returns
    %   the RAW and log paths. Each run netlist is <stem>_<runno><ext> in
    %   OutputFolder, or beside the source when OutputFolder is "". Beside the
    %   source, run numbers whose files exist already are skipped, and
    %   cleanupFiles leaves files that were there before the run.
    %   Callbacks run in MATLAB when the runner or the task is polled
    %   (isAlive, wait, active_threads, wait_completion, tasks).
    properties
        OutputFolder (1,1) string = ""
        Executable (1,1) string = ""
        ParallelSims (1,1) double {mustBePositive,mustBeInteger} = 4
        Timeout (1,1) double {mustBePositive} = 600
        Verbose (1,1) logical = false
    end
    properties (SetAccess=private)
        CommandLineSwitches (1,:) string = strings(1,0)
        ActiveTasks (1,:) cell = {}
        CompletedTasks (1,:) cell = {}
    end
    properties (Dependent)
        okSim
        failSim
        runno
    end
    properties (Access=private)
        RunCount (1,1) double = 0
        OkCount (1,1) double = 0
        FailCount (1,1) double = 0
        MadeFiles (1,:) string = strings(1,0)   % files beside a source that this runner made
        KeptFiles (1,:) string = strings(1,0)   % files beside a source that were there before
    end
    methods
        function obj=SimRunner(options)
            arguments
                options.OutputFolder (1,1) string = ""
                options.Executable (1,1) string = ""
                options.Simulator = []
                options.ParallelSims (1,1) double {mustBePositive,mustBeInteger} = 4
                options.Timeout (1,1) double {mustBePositive} = 600
                options.Verbose (1,1) logical = false
            end
            obj.OutputFolder=options.OutputFolder; obj.Executable=options.Executable;
            obj.ParallelSims=options.ParallelSims; obj.Timeout=options.Timeout; obj.Verbose=options.Verbose;
            if ~isempty(options.Simulator), obj.setSimulator(options.Simulator); end
            if strlength(obj.OutputFolder)>0&&~isfolder(obj.OutputFolder), mkdir(obj.OutputFolder); end
        end
        function x=get.okSim(obj), obj.updateCompleted(); x=obj.OkCount; end
        function x=get.failSim(obj), obj.updateCompleted(); x=obj.FailCount; end
        function x=get.runno(obj), x=obj.RunCount; end

        function task=run(obj,netlist,varargin)
            % Start a run in the background; [] when no slot frees up within the timeout.
            o=localParse(varargin,struct('WaitResource',{{"wait_resource",true}},'Callback',{{"callback",[]}}, ...
                'CallbackArgs',{{"callback_args",[]}},'Switches',{{"switches",strings(1,0)}},'Timeout',{{"timeout",[]}}, ...
                'RunFilename',{{"run_filename",""}},'CallbackOnError',{{"callback_on_error",false}},'ExeLog',{{"exe_log",false}}));
            args=obj.validateCallbackArgs(o.Callback,o.CallbackArgs);
            switches=localSwitches(o.Switches); if isempty(switches), switches=obj.CommandLineSwitches; end
            timeout=o.Timeout; if isempty(timeout), timeout=obj.Timeout; end
            [file,edits]=obj.prepareSim(netlist,o.RunFilename);
            started=tic; task=[];
            while toc(started)<timeout+1
                if ~o.WaitResource||obj.activeThreads()<obj.ParallelSims
                    task=ltspice.RunTask(Runno=obj.RunCount,NetlistFile=file,Executable=obj.Executable, ...
                        Callback=o.Callback,CallbackArgs=args,Switches=switches,Timeout=timeout, ...
                        CallbackOnError=logical(o.CallbackOnError),ExeLog=logical(o.ExeLog),Verbose=obj.Verbose);
                    task.edits=edits; obj.ActiveTasks{end+1}=task; task.start();
                    return
                end
                pause(0.1);
            end
        end
        function [raw,log]=runNow(obj,netlist,varargin)
            % Run synchronously; returns the RAW and log paths ("" for a missing file).
            o=localParse(varargin,struct('Switches',{{"switches",strings(1,0)}},'RunFilename',{{"run_filename",""}}, ...
                'Timeout',{{"timeout",[]}},'ExeLog',{{"exe_log",false}}));
            switches=localSwitches(o.Switches); if isempty(switches), switches=obj.CommandLineSwitches; end
            timeout=o.Timeout; if isempty(timeout), timeout=obj.Timeout; end
            [file,edits]=obj.prepareSim(netlist,o.RunFilename);
            task=ltspice.RunTask(Runno=obj.RunCount,NetlistFile=file,Executable=obj.Executable, ...
                Switches=switches,Timeout=timeout,ExeLog=logical(o.ExeLog),Verbose=obj.Verbose);
            task.edits=edits; task.run();
            obj.CompletedTasks{end+1}=task;
            if task.retcode==0, obj.OkCount=obj.OkCount+1; else, obj.FailCount=obj.FailCount+1; end
            raw=task.raw_file; log=task.log_file;
        end
        function results=runMany(obj,netlist,parameterSets,options)
            % MATLAB extra: one ltspice.run per parameter struct, optionally with parfor.
            arguments, obj; netlist (1,1) string {mustBeFile}; parameterSets (1,:) cell; options.UseParallel (1,1) logical=false, end
            root=obj.OutputFolder; if strlength(root)==0, root=string(fullfile(tempdir,"ltspice_knowhow_runs")); end
            exe=obj.Executable; results=cell(size(parameterSets));
            if options.UseParallel
                if isempty(ver('parallel')), error("ltspice:ParallelToolbox","Parallel Computing Toolbox is required."); end
                parfor k=1:numel(parameterSets)
                    results{k}=ltspice.run(netlist,Parameters=parameterSets{k},Executable=exe,OutputDirectory=fullfile(root,sprintf("run_%06d",k)));
                end
            else
                for k=1:numel(parameterSets)
                    results{k}=ltspice.run(netlist,Parameters=parameterSets{k},Executable=exe,OutputDirectory=fullfile(root,sprintf("run_%06d",k)));
                end
            end
        end
        function addCommandLineSwitch(obj,switchName,path)
            if nargin<3, path=""; end
            obj.CommandLineSwitches=[obj.CommandLineSwitches,ltspice.LTspice.validSwitch(switchName,path)];
        end
        function clearCommandLineSwitches(obj), obj.CommandLineSwitches=strings(1,0); end
        function n=activeThreads(obj), obj.updateCompleted(); n=numel(obj.ActiveTasks); end
        function updateCompleted(obj)
            % Move finished tasks to CompletedTasks and count them (retcode 0 = ok).
            k=1;
            while k<=numel(obj.ActiveTasks)
                task=obj.ActiveTasks{k};
                if task.isAlive(), k=k+1; continue, end
                if task.retcode==0, obj.OkCount=obj.OkCount+1; else, obj.FailCount=obj.FailCount+1; end
                obj.ActiveTasks(k)=[]; obj.CompletedTasks{end+1}=task;
            end
        end
        function answer=waitCompletion(obj,timeout,abortAllOnTimeout)
            % Wait for every run; true when no run failed.
            if nargin<2, timeout=[]; end
            if nargin<3, abortAllOnTimeout=false; end
            obj.updateCompleted(); started=tic;
            while ~isempty(obj.ActiveTasks)
                pause(0.1); obj.updateCompleted();
                if ~isempty(timeout)&&toc(started)>timeout
                    if abortAllOnTimeout, obj.killAllSpice(); end
                    answer=false; return
                end
            end
            answer=obj.FailCount==0;
        end
        function info=simInfo(obj)
            % Run number -> struct of netlist_file, raw_file, log_file, retcode, exception_text,
            % callback_return, start_time, stop_time and edits.
            obj.updateCompleted(); info=dictionary();
            for k=1:numel(obj.CompletedTasks)
                t=obj.CompletedTasks{k};
                v=struct('netlist_file',t.netlist_file,'raw_file',t.raw_file,'log_file',t.log_file,'retcode',t.retcode, ...
                    'exception_text',t.exception_text,'callback_return',{t.callback_return},'start_time',t.start_time, ...
                    'stop_time',t.stop_time,'edits',t.edits);
                info(t.runno)={v};
            end
        end
        function list=tasks(obj,conditions)
            % Finished, successful tasks (waits for active ones), filtered by CONDITIONS:
            % [] for all, a function handle on a RunTask, or a struct of component -> value(s).
            if nargin<2, conditions=[]; end
            obj.waitCompletion();
            list={};
            for k=1:numel(obj.CompletedTasks)
                t=obj.CompletedTasks{k};
                if localMatch(t,conditions)&&t.retcode==0, list{end+1}=t; end %#ok<AGROW>
            end
        end
        function killAllSpice(obj)
            % Stop the LTspice runs this runner started (not other LTspice processes on the host).
            for k=1:numel(obj.ActiveTasks), obj.ActiveTasks{k}.cancel(); end
            obj.updateCompleted();
        end
        function cleanupFiles(obj)
            % Delete the netlists, logs and RAW files this runner's completed runs made.
            obj.updateCompleted();
            for k=1:numel(obj.CompletedTasks)
                t=obj.CompletedTasks{k};
                for f=localRunFiles(t.netlist_file)
                    if isfile(f)&&~any(strcmpi(f,obj.KeptFiles)), delete(f); end
                end
            end
        end
        function path=createNetlist(~,ascFile,varargin), path=ltspice.LTspice.createNetlist(ascFile,varargin{:}); end
        function answer=createRawFileWith(obj,rawFilename,save,conditions)
            % Write one RAW holding the SAVE traces of every matching run, tagged with the
            % run number (V(out) of run 3 -> V(out_3)), on the merged axis of all runs.
            % True when every matching run had a RAW file.
            if nargin<4, conditions=[]; end
            list=obj.tasks(conditions); answer=true;
            if isempty(list), answer=false; return, end
            writer=[];
            for k=1:numel(list)
                task=list{k};
                if strlength(task.raw_file)==0||~isfile(task.raw_file), answer=false; continue, end
                raw=ltspice.RawRead(task.raw_file);
                if isempty(writer)
                    title=raw.getRawProperties(); if isfield(title,'Title'), title=string(title.Title); else, title=raw.getPlotName(); end
                    writer=ltspice.RawWrite(title,fastacces=true,numtype="auto",encoding="utf_16_le");
                end
                writer.addTracesFromRaw(raw,cellstr(string(save)),force_axis_alignment=true,add_tag=task.runno);
            end
            if isempty(writer), answer=false; return, end
            writer.save(obj.onOutputFolder(rawFilename));
        end
        function exportSimLog(obj,path)
            % Write simInfo as JSON.
            info=obj.simInfo(); rows=struct('runno',{},'info',{});
            if numEntries(info)>0
                k=keys(info); v=values(info);
                for j=1:numel(k), rows(end+1)=struct('runno',k(j),'info',v{j}); end %#ok<AGROW>
            end
            f=fopen(obj.onOutputFolder(path),'w'); if f<0, error("ltspice:Write","Cannot write %s",path); end
            c=onCleanup(@()fclose(f)); fprintf(f,'%s',jsonencode(rows,PrettyPrint=true)); clear c
        end
        function setSimulator(obj,simulator)
            % A createFrom struct, an executable path, or the ltspice.LTspice class name.
            if isstruct(simulator)&&isfield(simulator,'executable'), obj.Executable=string(simulator.executable);
            elseif (isstring(simulator)||ischar(simulator))&&string(simulator)=="ltspice.LTspice", obj.Executable="";
            elseif isstring(simulator)||ischar(simulator), obj.Executable=string(simulator);
            else, error("ltspice:Simulator","Unsupported simulator: pass a createFrom struct or an executable path.");
            end
        end
        function args=validateCallbackArgs(~,callback,args)
            % Check CALLBACK takes raw, log and then exactly the CALLBACK_ARGS (cell or struct).
            if nargin<3, args=[]; end
            if isempty(callback), args=[]; return, end
            if ~isa(callback,'function_handle'), error("ltspice:Callback","The callback must be a function handle."); end
            n=nargin(callback);
            if n>=0&&n<2, error("ltspice:Callback","The callback must take at least two arguments (raw file, log file)."); end
            if n>2||n<0
                if n>2&&isempty(args), error("ltspice:CallbackArgs","The callback takes %d arguments but no callback_args were given.",n); end
                if ~isempty(args)&&~iscell(args)&&~isstruct(args), error("ltspice:CallbackArgs","callback_args must be a cell or a struct."); end
                given=0; if iscell(args), given=numel(args); elseif isstruct(args), given=numel(fieldnames(args)); end
                if n>2&&given~=n-2, error("ltspice:CallbackArgs","The callback takes %d arguments, but %d callback_args were given.",n,given); end
            elseif ~isempty(args)
                error("ltspice:CallbackArgs","The callback takes only the raw and log files, but callback_args were given.");
            end
        end
        % spicelib spelling aliases.
        function [raw,log]=run_now(obj,varargin), [raw,log]=obj.runNow(varargin{:}); end
        function add_command_line_switch(obj,varargin), obj.addCommandLineSwitch(varargin{:}); end
        function clear_command_line_switches(obj), obj.clearCommandLineSwitches(); end
        function x=active_threads(obj), x=obj.activeThreads(); end
        function update_completed(obj), obj.updateCompleted(); end
        function x=wait_completion(obj,varargin), x=obj.waitCompletion(varargin{:}); end
        function x=sim_info(obj), x=obj.simInfo(); end
        function kill_all_spice(obj), obj.killAllSpice(); end
        function kill_all_ltspice(obj), obj.killAllSpice(); end
        function cleanup_files(obj), obj.cleanupFiles(); end
        function file_cleanup(obj), obj.cleanupFiles(); end
        function x=create_netlist(obj,varargin), x=obj.createNetlist(varargin{:}); end
        function x=create_raw_file_with(obj,varargin), x=obj.createRawFileWith(varargin{:}); end
        function export_sim_log(obj,varargin), obj.exportSimLog(varargin{:}); end
        function set_simulator(obj,varargin), obj.setSimulator(varargin{:}); end
        function x=validate_callback_args(obj,varargin), x=obj.validateCallbackArgs(varargin{:}); end
    end
    methods (Access=private)
        function path=onOutputFolder(obj,file)
            if strlength(obj.OutputFolder)>0, [~,n,e]=fileparts(string(file)); path=fullfile(obj.OutputFolder,n+e);
            else, path=string(file); end
        end
        function [file,edits]=prepareSim(obj,netlist,runFilename)
            obj.RunCount=obj.RunCount+1; runFilename=string(runFilename);
            edits=struct('Name',{},'Value',{},'Type',{});
            if isobject(netlist)&&isprop(netlist,'circuit_file')&&ismethod(netlist,'saveNetlist')
                source=string(netlist.circuit_file);
                file=obj.runFile(source,runFilename);
                netlist.saveNetlist(file);
                if isprop(netlist,'NetlistUpdates')&&~isempty(netlist.NetlistUpdates), edits=netlist.NetlistUpdates; end
                obj.stageDependencies(source,file);
            elseif (isstring(netlist)||ischar(netlist))&&isfile(netlist)
                source=string(java.io.File(char(netlist)).getCanonicalPath());
                file=obj.runFile(source,runFilename);
                if ~strcmpi(file,source), copyfile(source,file,'f'); end
                obj.stageDependencies(source,file);
            else
                error("ltspice:NetlistRequired","netlist must be an existing file or an editor (SpiceEditor, AscEditor).");
            end
            file=string(java.io.File(char(file)).getAbsolutePath());
        end
        function file=runFile(obj,source,name)
            % Path of the run netlist. Beside the source, existing files are not run files:
            % their numbers are skipped, and those a given NAME reuses are kept by cleanupFiles.
            given=strlength(name)>0; if ~given, name=obj.runFileName(source); end
            file=localAbsolute(obj.placeBeside(source,name));
            if ~strcmpi(localAbsolute(fileparts(file)),localAbsolute(fileparts(localAbsolute(source)))), return, end
            while ~given&&any(isfile(localRunFiles(file)))
                obj.RunCount=obj.RunCount+1; file=localAbsolute(obj.placeBeside(source,obj.runFileName(source)));
            end
            files=localRunFiles(file); there=isfile(files);
            obj.KeptFiles=union(obj.KeptFiles,setdiff(files(there),obj.MadeFiles),"stable");
            obj.MadeFiles=union(obj.MadeFiles,files(~there),"stable");
        end
        function name=runFileName(obj,source)
            [~,stem,ext]=fileparts(source); name=sprintf("%s_%d%s",stem,obj.RunCount,ext);
        end
        function file=placeBeside(obj,source,name)
            if strlength(obj.OutputFolder)>0
                if ~isfolder(obj.OutputFolder), mkdir(obj.OutputFolder); end
                file=fullfile(obj.OutputFolder,name);
            else
                file=fullfile(fileparts(source),name);
            end
        end
        function stageDependencies(obj,source,file)
            % Copy the files a netlist includes when the run netlist sits in another folder.
            % A copy that changed is replaced once the runs that may read it have ended.
            sourceFolder=string(java.io.File(char(fileparts(source))).getCanonicalPath());
            target=string(fileparts(file));
            if strcmpi(sourceFolder,string(java.io.File(char(target)).getCanonicalPath())), return, end
            [~,~,ext]=fileparts(source);
            try
                if lower(ext)==".asc", m=ltspice.collectSchematicDependencies(source); else, m=ltspice.collectDependencies(source); end
            catch
                return
            end
            for path=m.local_files(:)'
                if strcmpi(path,source), continue, end
                if ~startsWith(lower(path),lower(sourceFolder)), continue, end
                relative=extractAfter(path,strlength(sourceFolder)+1);
                if strlength(relative)==0||startsWith(relative,".."), continue, end
                destination=fullfile(target,relative); folder=fileparts(destination);
                if ~isfolder(folder), mkdir(folder); end
                if isfile(destination)
                    if localSameContent(path,destination), continue, end
                    while obj.activeThreads()>0, pause(0.05); end
                end
                copyfile(path,destination,'f');
            end
        end
    end
end

function path=localAbsolute(path), path=string(java.io.File(char(path)).getCanonicalPath()); end
function files=localRunFiles(netlist)
% Every file a run of NETLIST may write, the netlist first.
[folder,stem,ext]=fileparts(netlist);
files=[netlist,fullfile(folder,stem+[".raw",".log",".fail",".exe.log",".log.raw",".op.raw",".db"])];
if lower(ext)==".asc", files(end+1)=fullfile(folder,stem+".net"); end
end
function same=localSameContent(a,b)
da=dir(a); db=dir(b); same=da.bytes==db.bytes; if ~same, return, end
same=isequal(localRead(a),localRead(b));
end
function bytes=localRead(path)
f=fopen(path,'r'); if f<0, error("ltspice:Read","Cannot read %s",path); end
c=onCleanup(@()fclose(f)); bytes=fread(f,Inf,'*uint8');
end
function o=localParse(args,spec)
% Name-value pairs with MATLAB or spicelib names, e.g. WaitResource or wait_resource.
names=fieldnames(spec); o=struct();
for k=1:numel(names), o.(names{k})=spec.(names{k}){2}; end
if mod(numel(args),2)~=0, error("ltspice:Arguments","Options must be name-value pairs."); end
for k=1:2:numel(args)
    given=lower(string(args{k})); hit=false;
    for j=1:numel(names)
        if given==lower(string(names{j}))||given==lower(spec.(names{j}){1}), o.(names{j})=args{k+1}; hit=true; break, end
    end
    if ~hit, error("ltspice:Arguments","Unknown option: %s",args{k}); end
end
end
function s=localSwitches(v)
if isempty(v), s=strings(1,0); else, s=reshape(string(v),1,[]); end
end
function answer=localMatch(task,conditions)
if isempty(conditions), answer=true; return, end
if isa(conditions,'function_handle'), answer=logical(conditions(task)); return, end
% A struct (component names that are valid field names) or a dictionary
% (any name, e.g. "XU1:R1") of component -> value or list of values.
answer=false; if isempty(task.edits), return, end
if isa(conditions,'dictionary'), names=cellstr(keys(conditions)); get=@(n)conditions(string(n));
else, names=fieldnames(conditions); get=@(n)conditions.(n); end
for k=1:numel(names)
    wanted=get(names{k}); if iscell(wanted)&&isscalar(wanted)&&iscell(wanted{1}), wanted=wanted{1}; end
    if iscell(wanted), wanted=string(wanted); end
    found=false;
    for u=task.edits(:)'
        if strcmpi(u.Name,names{k})&&any(string(u.Value)==string(wanted)), found=true; break, end
    end
    if ~found, return, end
end
answer=true;
end
function name=localTag(name,runno)
t=regexp(name,'^([IViv])\(([^)]+)\)$','tokens','once');
if isempty(t), name=sprintf("%s_%d",name,runno); else, name=sprintf("%s(%s_%d)",t{1},t{2},runno); end
end
