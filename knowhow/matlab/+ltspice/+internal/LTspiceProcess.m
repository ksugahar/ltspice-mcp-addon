classdef LTspiceProcess < handle
    %LTSPICEPROCESS One LTspice process started in the background.
    %   P = ltspice.internal.LTspiceProcess.start(EXE, FILE, Mode="run",
    %   Switches=..., RawFormat=..., ExeLog=...) starts LTspice without
    %   waiting. hasExited, wait, exitCode, output and kill manage it. On
    %   Windows the process is a hidden pwsh Start-Process wrapper, so
    %   kill stops the whole tree; elsewhere it is a java Process.
    properties (SetAccess=private)
        Process
        Kind (1,1) string = ""
        Netlist (1,1) string = ""
        StdoutFile (1,1) string = ""
        StderrFile (1,1) string = ""
        ExeLog (1,1) logical = false
        ExeLogFile (1,1) string = ""
        Arguments (1,:) string = strings(1,0)
    end
    properties (Access=private)
        Collected (1,1) logical = false
        Text (1,1) string = ""
    end
    methods (Static)
        function obj=start(executable,netlist,options)
            arguments
                executable (1,1) string
                netlist (1,1) string
                options.Mode (1,1) string {mustBeMember(options.Mode,["run","netlist"])} = "run"
                options.Switches (1,:) string = strings(1,0)
                options.RawFormat (1,1) string {mustBeMember(options.RawFormat,["ascii","binary"])} = "binary"
                options.ExeLog (1,1) logical = false
            end
            obj=ltspice.internal.LTspiceProcess();
            obj.Netlist=netlist; obj.ExeLog=options.ExeLog;
            [folder,stem]=fileparts(netlist);
            obj.ExeLogFile=fullfile(folder,stem+".exe.log");
            if options.Mode=="run"
                if ispc, head=["-Run","-b"]; else, head="-b"; end
                if options.RawFormat=="ascii", head(end+1)="-ascii"; end
            else
                head="-netlist";
            end
            obj.Arguments=[head,netlist,options.Switches];
            obj.StdoutFile=netlist+".stdout.txt"; obj.StderrFile=netlist+".stderr.txt";
            if ispc
                quoted=arrayfun(@(x)"'"+replace(x,"'","''")+"'",obj.Arguments);
                script="$p=Start-Process -FilePath '"+replace(executable,"'","''")+"' -ArgumentList @("+join(quoted,",")+ ...
                    ") -RedirectStandardOutput '"+replace(obj.StdoutFile,"'","''")+"' -RedirectStandardError '"+ ...
                    replace(obj.StderrFile,"'","''")+"' -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode";
                encoded=matlab.net.base64encode(unicode2native(char(script),'UTF-16LE'));
                info=System.Diagnostics.ProcessStartInfo();
                info.FileName='pwsh'; info.Arguments='-NoLogo -NoProfile -NonInteractive -EncodedCommand '+string(encoded);
                info.UseShellExecute=false; info.CreateNoWindow=true;
                process=System.Diagnostics.Process(); process.StartInfo=info;
                if ~process.Start(), error("ltspice:ProcessStart","Could not start LTspice."); end
                obj.Process=process; obj.Kind="dotnet";
            else
                list=java.util.ArrayList(); list.add(java.lang.String(char(executable)));
                for a=obj.Arguments, list.add(java.lang.String(char(a))); end
                builder=java.lang.ProcessBuilder(list);
                builder.redirectOutput(java.io.File(char(obj.StdoutFile)));
                builder.redirectError(java.io.File(char(obj.StderrFile)));
                obj.Process=builder.start(); obj.Kind="java";
            end
        end
    end
    methods
        function answer=hasExited(obj)
            if obj.Kind=="dotnet", answer=logical(obj.Process.HasExited); else, answer=~obj.Process.isAlive(); end
        end
        function answer=wait(obj,timeout_s)
            % Wait up to timeout_s seconds; true when the process has exited.
            if nargin<2, timeout_s=Inf; end
            started=tic;
            while ~obj.hasExited() && toc(started)<=timeout_s, pause(0.05); end
            answer=obj.hasExited();
        end
        function code=exitCode(obj)
            if ~obj.hasExited(), code=NaN; return, end
            if obj.Kind=="dotnet", code=double(obj.Process.ExitCode); else, code=double(obj.Process.exitValue()); end
        end
        function text=output(obj)
            % Console output of the finished process; written to <stem>.exe.log when ExeLog.
            if ~obj.Collected && obj.hasExited()
                text="";
                for file=[obj.StdoutFile,obj.StderrFile]
                    if isfile(file), text=text+string(fileread(file)); delete(file); end
                end
                obj.Text=text; obj.Collected=true;
                if obj.ExeLog
                    f=fopen(obj.ExeLogFile,'w'); if f>=0, fprintf(f,'%s',text); fclose(f); end
                end
            end
            text=obj.Text;
        end
        function terminated=kill(obj)
            if obj.hasExited(), terminated=true; return, end
            if obj.Kind=="dotnet"
                terminated=ltspice.internal.terminateProcessTree(obj.Process);
            else
                obj.Process.destroyForcibly(); obj.Process.waitFor(5,java.util.concurrent.TimeUnit.SECONDS);
                terminated=~obj.Process.isAlive();
            end
        end
        function delete(obj)
            if ~isempty(obj.Process) && ~obj.hasExited(), obj.kill(); end
        end
    end
end
