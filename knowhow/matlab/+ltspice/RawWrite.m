classdef RawWrite < handle
    %RAWWRITE Write RAW files that LTspice and spicelib open (spicelib 1.6.4 RawWrite).
    %   W = ltspice.RawWrite(PLOTNAME, Name=Value) with PlotName (plot_name),
    %   FastAccess (fastacces/fastaccess, default true), NumType (numtype:
    %   "auto", "real", "double" or "complex") and Encoding (encoding:
    %   "utf_16_le", the default LTspice expects, or "utf_8"). Format="ascii"
    %   writes a "Values:" file instead of the binary layout spicelib writes.
    %   The first trace added is the axis and decides the plot type.
    properties
        PlotName (1,1) string = ""
        FastAccess (1,1) logical = true
        NumType (1,1) string = "auto"
        Encoding (1,1) string = "utf_16_le"
        Format (1,1) string {mustBeMember(Format,["binary","ascii"])} = "binary"
        FlagForward (1,1) logical = false
        FlagLog (1,1) logical = false
        Offset (1,1) double = 0
    end
    properties (SetAccess=private), Traces (1,:) cell={}; end
    methods
        function obj=RawWrite(varargin)
            if mod(numel(varargin),2)==1, varargin=[{'PlotName'},varargin]; end
            encodingGiven=false;
            for k=1:2:numel(varargin)
                value=varargin{k+1};
                switch lower(string(varargin{k}))
                    case {"plotname","plot_name"}, if ~isempty(value), obj.PlotName=string(value); end
                    case {"fastaccess","fastacces"}, obj.FastAccess=logical(value);
                    case "numtype", obj.NumType=lower(string(value));
                    case "encoding", obj.Encoding=localEncoding(value); encodingGiven=true;
                    case "format", obj.Format=lower(string(value));
                    otherwise, error("ltspice:RawWriteOption","Unknown RawWrite option: %s",string(varargin{k}));
                end
            end
            if ~ismember(obj.NumType,["auto","real","double","complex"]), error("ltspice:RawWriteOption","numtype must be auto, real, double or complex."); end
            % LTspice writes ASCII RAW files as UTF-8.
            if obj.Format=="ascii" && ~encodingGiven, obj.Encoding="utf_8"; end
        end
        function addTrace(obj,trace)
            if ~isa(trace,'ltspice.Trace'), error("ltspice:TraceRequired","Expected ltspice.Trace."); end
            if isempty(obj.Traces)
                switch trace.WhatType
                    case "time", name="Transient Analysis"; numType="real";
                    case "frequency"
                        if (trace.NumericalType~="complex" && obj.NumType~="complex") || contains(obj.PlotName,"Noise")
                            name="Noise Spectral Density - (V/Hz½ or A/Hz½)"; numType="real";
                        else, name="AC Analysis"; numType="complex"; end
                    case {"voltage","current"}, name="DC transfer characteristic"; numType="real";
                    case "param", name="Operating Point"; numType="real";
                    otherwise, error("ltspice:RawWriteAxis","First Trace needs to be either 'time', 'frequency', 'param', 'voltage' or 'current'.");
                end
                if obj.PlotName=="", obj.PlotName=name; end
                if obj.NumType=="auto", obj.NumType=numType; end
            elseif numel(trace.Data)~=numel(obj.Traces{1}.Data)
                error("ltspice:TraceLength","The trace needs to be the same size as trace 0.");
            end
            if obj.NumType~="complex"&&any(imag(trace.Data)~=0)
                error("ltspice:RawTypeMismatch","Trace %s is complex, but the file stores %s data; use a complex ""frequency"" axis or numtype=""complex"".",trace.Name,obj.NumType);
            end
            obj.Traces{end+1}=trace;
        end
        function trace=getTrace(obj,reference)
            if isnumeric(reference)
                if ~isscalar(reference)||~isfinite(reference)||fix(reference)~=reference
                    error("ltspice:TraceNotFound","Trace index must be a finite integer scalar.");
                end
                j=double(reference)+1;   % spicelib integer trace references are zero-based.
            else
                j=find(cellfun(@(x)x.Name==string(reference),obj.Traces),1);
            end
            if isempty(j)||j<1||j>numel(obj.Traces),error("ltspice:TraceNotFound","Trace not found: %s",string(reference));end
            trace=obj.Traces{j};
        end
        function addTracesFromRaw(obj,other,traceFilter,varargin)
            %ADDTRACESFROMRAW Copy traces of a RawRead into this file.
            %   Options (camelCase or spicelib snake_case): ForceAxisAlignment
            %   (merge both axes and interpolate every trace onto the result),
            %   AdmissibleError (1e-11, axis points closer than this are one
            %   point), Step (0-based step of OTHER to copy), MinimumTimestep
            %   (drop merged axis points closer than this to the previous one),
            %   RenameFormat ("{}" is the net name, "{key}" another option) and
            %   AddTag (appends "_TAG" to the net name inside V()/I()).
            if ~isa(other,'ltspice.RawRead'), error("ltspice:RawReadRequired","Expected ltspice.RawRead."); end
            o=struct('force',false,'tolerance',1e-11,'step',0,'minimum',0,'format',missing,'tag',missing); extra=struct();
            for k=1:2:numel(varargin)
                key=lower(string(varargin{k})); value=varargin{k+1};
                switch key
                    case {"forceaxisalignment","force_axis_alignment"}, o.force=logical(value);
                    case {"admissibleerror","admissible_error"}, o.tolerance=double(value);
                    case "step", o.step=double(value);
                    case {"minimumtimestep","minimum_timestep"}, o.minimum=double(value);
                    case {"renameformat","rename_format"}, o.format=string(value);
                    case {"addtag","add_tag"}, o.tag=string(value);
                    otherwise, extra.(matlab.lang.makeValidName(varargin{k}))=value;
                end
            end
            if ~ismissing(o.tag), extra.add_tag=o.tag; end
            traceFilter=string(traceFilter);
            otherFlags=other.flags;
            if any(otherFlags=="complex"), otherType="complex"; elseif any(otherFlags=="double"), otherType="double"; else, otherType="real"; end
            otherAxis=other.getAxis(o.step);
            if ~isempty(obj.Traces)
                if obj.NumType~=otherType
                    error("ltspice:RawTypeMismatch","The two instances should have the same type: source is %s and destination is %s.",otherType,obj.NumType);
                end
                axisTrace=other.getTraceObject(0);
                if obj.Traces{1}.WhatType~=axisTrace.WhatType
                    error("ltspice:RawAxisMismatch","The two instances should have the same axis type: source is %s and destination is %s.",axisTrace.WhatType,obj.Traces{1}.WhatType);
                end
                if isempty(traceFilter), return, end
            else
                obj.NumType=otherType; obj.FlagLog=any(otherFlags=="log"); obj.FlagForward=any(otherFlags=="forward");
                obj.PlotName=other.getPlotName(); axisTrace=other.getTraceObject(0);
                obj.Traces={ltspice.Trace(axisTrace.Name,otherAxis,axisTrace.WhatType,axisTrace.NumericalType)};
                o.force=false; o.minimum=0;
            end
            incoming=cell(1,numel(traceFilter));
            for k=1:numel(traceFilter)
                source=other.getTraceObject(traceFilter(k));
                incoming{k}=ltspice.Trace(localRename(traceFilter(k),o.format,extra),source.getWave(o.step),source.WhatType,source.NumericalType);
            end
            if o.force || o.minimum>0
                mine=obj.Traces{1}.Data; merged=localMerge(real(mine),real(otherAxis),o.tolerance);
                if o.minimum>0, merged=localThin(merged,o.minimum); end
                axisTrace=obj.Traces{1};
                for k=2:numel(obj.Traces)
                    t=obj.Traces{k}; obj.Traces{k}=ltspice.Trace(t.Name,localInterp(real(mine),t.Data,merged),t.WhatType,t.NumericalType);
                end
                for k=1:numel(incoming)
                    t=incoming{k}; incoming{k}=ltspice.Trace(t.Name,localInterp(real(otherAxis),t.Data,merged),t.WhatType,t.NumericalType);
                end
                axisData=merged; if ~isreal(mine), axisData=complex(merged); end
                obj.Traces{1}=ltspice.Trace(axisTrace.Name,axisData,axisTrace.WhatType,axisTrace.NumericalType);
            elseif numel(obj.Traces{1}.Data)~=numel(otherAxis)
                error("ltspice:RawAxisMismatch","The two instances should have the same size. To avoid this use ForceAxisAlignment=true.");
            else
                mine=real(obj.Traces{1}.Data(:)); theirs=real(otherAxis(:));
                if any(abs(mine-theirs)>max(o.tolerance,1e-12*max(abs(mine))))
                    error("ltspice:RawAxisMismatch","The two instances have the same size but different axis points. To merge them use ForceAxisAlignment=true.");
                end
            end
            obj.Traces=[obj.Traces,incoming];
        end
        function save(obj,filename)
            if isempty(obj.Traces),error("ltspice:NoTraces","At least one trace is required.");end
            n=numel(obj.Traces{1}.Data); m=numel(obj.Traces); numType=obj.NumType; if numType=="auto", numType="real"; end
            % Complex files are written point by point, so they do not claim fast access.
            fast=obj.FastAccess && numType~="complex" && obj.Format=="binary";
            flags=numType; if obj.FlagForward, flags=flags+" forward"; end, if obj.FlagLog, flags=flags+" log"; end
            if fast, flags=flags+" fastaccess"; end
            header=["Title: * MATLAB ltspice.RawWrite"
                "Date: "+string(datetime('now','Format','eee MMM dd HH:mm:ss yyyy','Locale','en_US'))
                "Plotname: "+obj.PlotName
                "Flags: "+flags
                "No. Variables: "+m
                sprintf("No. Points: %12d",n)
                sprintf("Offset:   %.16e",obj.Offset)
                "Command: Linear Technology Corporation LTspice XVII"
                "Variables:"];
            for j=1:m, header(end+1,1)=sprintf("\t%d\t%s\t%s",j-1,obj.Traces{j}.Name,obj.Traces{j}.WhatType); end %#ok<AGROW>
            f=fopen(filename,'wb','ieee-le'); if f<0,error("ltspice:Write","Cannot write %s",filename);end
            c=onCleanup(@()fclose(f));
            if obj.Format=="ascii"
                lines=[header;"Values:"];
                for i=1:n
                    for j=1:m
                        v=obj.Traces{j}.Data(i); if j==1, prefix=sprintf('%d\t',i-1); else, prefix=sprintf('\t'); end
                        if numType=="complex", lines(end+1,1)=sprintf('%s%.17g,%.17g',prefix,real(v),imag(v)); %#ok<AGROW>
                        else, lines(end+1,1)=sprintf('%s%.17g',prefix,real(v)); end %#ok<AGROW>
                    end
                end
                fwrite(f,localBytes(join(lines,newline)+newline,obj.Encoding),'uint8');
                return
            end
            fwrite(f,localBytes(join([header;"Binary:"],newline)+newline,obj.Encoding),'uint8');
            types=repmat(numType,1,m); if numType=="real", types(1)="double"; end
            if fast
                for j=1:m, fwrite(f,localEncode(obj.Traces{j}.Data,types(j)),'uint8'); end
            else
                blocks=cell(1,m); sizes=zeros(1,m);
                for j=1:m, b=localEncode(obj.Traces{j}.Data,types(j)); sizes(j)=numel(b)/n; blocks{j}=reshape(b,sizes(j),n); end
                fwrite(f,reshape(vertcat(blocks{:}),1,[]),'uint8');
            end
        end
        function add_trace(obj,t),obj.addTrace(t);end
        function add_traces_from_raw(obj,varargin),obj.addTracesFromRaw(varargin{:});end
        function t=get_trace(obj,r),t=obj.getTrace(r);end
    end
end
function encoding=localEncoding(value)
value=lower(replace(string(value),"-","_"));
if ismember(value,["utf_16_le","utf_16le","utf16le"]), encoding="utf_16_le";
elseif ismember(value,["utf_8","utf8"]), encoding="utf_8";
else, error("ltspice:RawWriteOption","Encoding must be utf_16_le or utf_8."); end
end
function bytes=localBytes(text,encoding)
if encoding=="utf_16_le", bytes=unicode2native(char(text),'UTF-16LE'); else, bytes=unicode2native(char(text),'UTF-8'); end
end
function bytes=localEncode(data,type)
switch type
    case "real", v=single(real(data(:)));
    case "double", v=double(real(data(:)));
    otherwise, d=complex(double(data(:))); v=reshape([real(d).';imag(d).'],[],1);
end
bytes=typecast(v.','uint8'); [~,~,endian]=computer;
if endian=='B', error("ltspice:Write","Big-endian hosts are not supported."); end
bytes=reshape(bytes,1,[]);
end
function name=localRename(name,format,extra)
if ismissing(format) && ~isfield(extra,"add_tag"), return, end
parts=regexp(char(name),'^([IViv])\(([^)]+)\)$','tokens','once');
if isempty(parts), inner=name; else, inner=string(parts{2}); end
if ~ismissing(format)
    renamed=replace(format,"{}",inner); keys=fieldnames(extra);
    for k=1:numel(keys), renamed=replace(renamed,"{"+keys{k}+"}",string(extra.(keys{k}))); end
else
    renamed=inner+"_"+extra.add_tag;
end
if isempty(parts), name=renamed; else, name=string(parts{1})+"("+renamed+")"; end
end
function merged=localMerge(mine,other,tolerance)
% Union of both axes; points within TOLERANCE of a point of this file are that point.
mine=mine(:); other=other(:); merged=zeros(numel(mine)+numel(other),1); e=1; i=1; n=0;
while e<=numel(mine) || i<=numel(other)
    if e>numel(mine), n=n+1; merged(n)=other(i); i=i+1; continue, end
    if i>numel(other), n=n+1; merged(n)=mine(e); e=e+1; continue, end
    delta=other(i)-mine(e);
    if abs(delta)<tolerance, n=n+1; merged(n)=mine(e); e=e+1; i=i+1;
    elseif delta<0, n=n+1; merged(n)=other(i); i=i+1;
    else, n=n+1; merged(n)=mine(e); e=e+1; end
end
merged=merged(1:n);
end
function axis=localThin(axis,minimum)
keep=true(size(axis)); last=axis(1);
for k=2:numel(axis)-1, if axis(k)-last<minimum, keep(k)=false; else, last=axis(k); end, end
axis=axis(keep);
end
function y=localInterp(x,v,xq)
[x,first]=unique(x(:),'stable'); v=v(first);
y=interp1(x,v(:),xq(:),'linear','extrap');
end
