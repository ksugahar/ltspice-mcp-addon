classdef RunTask < handle
    %RUNTASK One LTspice simulation, run in the background or in place.
    %   A SimRunner creates these. start() launches LTspice without
    %   waiting; isAlive() polls it and, once LTspice has exited, records
    %   retcode, raw_file and log_file and calls the callback. run() is the
    %   synchronous form. As in spicelib, a failed run renames its .log to
    %   .fail, and retcode is -1 before the run, -2 for an exception, a
    %   timeout or a missing RAW or log file, otherwise the LTspice exit code.
    %   RAW and log files an earlier run left under the same name are deleted
    %   before the start, so they are never returned as this run's.
    properties (SetAccess=private)
        runno (1,1) double = 0
        netlist_file (1,1) string = ""
        raw_file (1,1) string = ""
        log_file (1,1) string = ""
        retcode (1,1) double = -1
        callback_return = []
        exception_text (1,1) string = ""
        start_time (1,1) double = NaN   % posixtime, seconds
        stop_time (1,1) double = NaN
        Executable (1,1) string = ""
        Switches (1,:) string = strings(1,0)
        Timeout (1,1) double = 600
        Callback = []
        CallbackArgs = []
        CallbackOnError (1,1) logical = false
        ExeLog (1,1) logical = false
        Verbose (1,1) logical = false
    end
    properties (SetAccess=?ltspice.SimRunner)
        % Netlist updates of the editor this run came from (struct array Name, Value, Type).
        edits = struct('Name',{},'Value',{},'Type',{})
    end
    properties (Dependent)
        RawFile
        LogFile
        Status
    end
    properties (Access=private)
        Process = []
        Finished (1,1) logical = false
        Clock = []
    end
    methods
        function obj=RunTask(options)
            arguments
                options.Runno (1,1) double = 0
                options.NetlistFile (1,1) string = ""
                options.Executable (1,1) string = ""
                options.Callback = []
                options.CallbackArgs = []
                options.Switches (1,:) string = strings(1,0)
                options.Timeout (1,1) double {mustBePositive} = 600
                options.CallbackOnError (1,1) logical = false
                options.ExeLog (1,1) logical = false
                options.Verbose (1,1) logical = false
            end
            obj.runno=options.Runno; obj.netlist_file=options.NetlistFile; obj.Executable=options.Executable;
            obj.Callback=options.Callback; obj.CallbackArgs=options.CallbackArgs; obj.Switches=options.Switches;
            obj.Timeout=options.Timeout; obj.CallbackOnError=options.CallbackOnError; obj.ExeLog=options.ExeLog;
            obj.Verbose=options.Verbose;
        end
        function start(obj)
            % Launch LTspice and return at once.
            if ~isnan(obj.start_time), error("ltspice:TaskStarted","RunTask #%d was already started.",obj.runno); end
            obj.callback_return=[]; obj.raw_file=""; obj.log_file="";
            obj.start_time=posixtime(datetime('now')); obj.Clock=tic;
            obj.printInfo(@obj.log,sprintf(": Starting simulation %d: %s",obj.runno,obj.netlist_file));
            try
                exe=obj.Executable; if strlength(exe)==0, exe=ltspice.LTspice.spice_exe(); end
                if strlength(exe)==0||~isfile(exe), error("ltspice:ExecutableNotFound","Simulator executable not found."); end
                [folder,stem]=fileparts(obj.netlist_file);
                for old=fullfile(folder,stem+[ltspice.LTspice.raw_extension,".log",".fail"])
                    if isfile(old), delete(old); end
                    if isfile(old), error("ltspice:StaleOutput","Cannot delete the output of an earlier run: %s",old); end
                end
                obj.Process=ltspice.internal.LTspiceProcess.start(exe,obj.netlist_file,Switches=obj.Switches,ExeLog=obj.ExeLog);
            catch e
                obj.exception_text=string(e.identifier)+": "+string(e.message); obj.retcode=-2; obj.finish();
            end
        end
        function run(obj)
            % Run synchronously (spicelib RunTask.run).
            if isnan(obj.start_time), obj.start(); end
            while obj.isAlive(), pause(0.05); end
        end
        function answer=isAlive(obj)
            % True while LTspice runs; finishes the task when it has exited or timed out.
            answer=false;
            if obj.Finished||isnan(obj.start_time), return, end
            if obj.Process.hasExited()
                obj.Process.output(); obj.retcode=obj.Process.exitCode(); obj.finish();
            elseif toc(obj.Clock)>obj.Timeout
                obj.Process.kill(); obj.retcode=-2;
                obj.exception_text="ltspice:Timeout: LTspice exceeded the timeout of "+obj.Timeout+" s.";
                obj.finish();
            else
                answer=true;
            end
        end
        function answer=wait(obj,timeout)
            % Wait up to timeout seconds; true when the task has finished.
            if nargin<2, timeout=Inf; end
            t=tic; while obj.isAlive()&&toc(t)<timeout, pause(0.05); end
            answer=obj.Finished;
        end
        function results=getResults(obj)
            % [] while running; the callback's return when there is a callback; else {raw_file, log_file}.
            if obj.isAlive()||isnan(obj.start_time), results=[]; return, end
            if ~isempty(obj.Callback), results=obj.callback_return; else, results={obj.raw_file,obj.log_file}; end
        end
        function results=waitResults(obj,timeout)
            if nargin<2, timeout=Inf; end
            if isnan(obj.start_time), error("ltspice:TaskNotStarted","RunTask #%d was not started.",obj.runno); end
            if ~obj.wait(timeout), error("ltspice:Timeout","RunTask #%d did not finish within %g s.",obj.runno,timeout); end
            results=obj.getResults();
        end
        function value=value(obj,reference)
            % Value this run's editor gave to component REFERENCE, [] if it did not change it.
            value=[];
            for u=obj.edits(:)'
                if u.Type=="UpdateComponentValue" && strcmp(u.Name,string(reference)), value=u.Value; return, end
            end
        end
        function printInfo(obj,loggerFun,message)
            message=sprintf("RunTask #%d:%s",obj.runno,message);
            feval(loggerFun,message);
        end
        function cancel(obj)
            if ~isempty(obj.Process)&&~obj.Finished
                obj.Process.kill(); obj.retcode=-2; obj.exception_text="ltspice:Cancelled: the run was cancelled."; obj.finish();
            end
        end
        function x=get.RawFile(obj), x=obj.raw_file; end
        function x=get.LogFile(obj), x=obj.log_file; end
        function x=get.Status(obj)
            if isnan(obj.start_time), x="pending"; elseif obj.isAlive(), x="running";
            elseif obj.retcode==0, x="completed"; else, x="failed"; end
        end
        % spicelib spelling aliases.
        function x=get_results(obj), x=obj.getResults(); end
        function x=wait_results(obj,varargin), x=obj.waitResults(varargin{:}); end
        function print_info(obj,varargin), obj.printInfo(varargin{:}); end
        function x=is_alive(obj), x=obj.isAlive(); end
    end
    methods (Access=private)
        function finish(obj)
            obj.Finished=true; obj.stop_time=posixtime(datetime('now'));
            [folder,stem]=fileparts(obj.netlist_file);
            obj.log_file=fullfile(folder,stem+".log");
            someError=false;
            if obj.retcode==0
                obj.raw_file=fullfile(folder,stem+ltspice.LTspice.raw_extension);
                if isfile(obj.raw_file)&&isfile(obj.log_file)
                    obj.printInfo(@obj.log,sprintf("Simulation Successful. Time elapsed: %.3f s",obj.stop_time-obj.start_time));
                else
                    obj.printInfo(@obj.log,"Simulation Raw file or Log file were not found"); someError=true;
                    obj.retcode=-2; obj.exception_text="ltspice:MissingOutput: LTspice ended without an error but left no RAW or log file.";
                    if ~isfile(obj.raw_file), obj.raw_file=""; end
                    if ~isfile(obj.log_file), obj.log_file=""; end
                end
            else
                someError=true;
                obj.printInfo(@obj.log,sprintf("Simulation Aborted. Time elapsed: %.3f s",obj.stop_time-obj.start_time));
                if isfile(obj.log_file)
                    failed=fullfile(folder,stem+".fail"); movefile(obj.log_file,failed,'f'); obj.log_file=failed;
                end
            end
            if ~isempty(obj.Callback)&&(obj.CallbackOnError||~someError)
                try
                    args={};
                    if iscell(obj.CallbackArgs), args=obj.CallbackArgs;
                    elseif isstruct(obj.CallbackArgs), args=namedargs2cell(obj.CallbackArgs); end
                    if nargout(obj.Callback)==0, feval(obj.Callback,obj.raw_file,obj.log_file,args{:});
                    else, obj.callback_return=feval(obj.Callback,obj.raw_file,obj.log_file,args{:}); end
                catch e
                    obj.printInfo(@warningLog,string(e.message));
                end
                obj.stop_time=posixtime(datetime('now'));
            end
        end
        function log(obj,message)
            if obj.Verbose, fprintf("%s\n",message); end
        end
    end
end
function warningLog(message)
warning("ltspice:CallbackFailed","%s",message);
end
