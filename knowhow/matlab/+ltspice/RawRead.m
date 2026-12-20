classdef RawRead
    %RAWREAD MATLAB-native reader with the spicelib 1.6.4 RawRead interface.
    %   R = ltspice.RawRead(FILE) reads every plot of FILE; the methods act on
    %   the first plot, as in spicelib, and R.plots holds one RawRead per plot.
    %   R = ltspice.RawRead(FILE, TRACES) or TracesToRead=TRACES (also
    %   traces_to_read) reads only those traces up front ("*" or a comma list
    %   as in spicelib); other traces are read from the file when asked for.
    %   Dialect=... (also dialect) overrides the detected simulator dialect.
    properties (SetAccess=private), Data (1,1) struct; Path (1,1) string; end
    properties (Access=private), AllPlots struct; PlotIndex (1,1) double=1; ReadOptions cell={}; end
    properties (Dependent)
        aliases
        axis
        backannotations
        dialect
        encoding
        flags
        has_axis
        nPoints
        nVariables
        plots
        raw_params
        raw_type
        steps
    end
    methods
        function obj=RawRead(path,varargin)
            if nargin==0, return, end
            if mod(numel(varargin),2)==1, varargin=[{'TracesToRead'},varargin]; end
            traces=[]; dialectName=""; 
            for k=1:2:numel(varargin)
                switch lower(string(varargin{k}))
                    case {"tracestoread","traces_to_read"}, traces=varargin{k+1};
                    case "dialect", dialectName=string(varargin{k+1}); if isempty(dialectName)||ismissing(dialectName), dialectName=""; end
                    case "verbose"
                    otherwise, error("ltspice:RawReadOption","Unknown RawRead option: %s",string(varargin{k}));
                end
            end
            obj.Path=string(path); obj.ReadOptions={'Dialect',dialectName};
            data=ltspice.readRaw(obj.Path,TracesToRead=traces,Dialect=dialectName);
            obj.AllPlots=data.plots; obj.PlotIndex=1; obj.Data=obj.AllPlots(1);
        end
        function x=get.aliases(obj),x=obj.Data.aliases;end
        function x=get.axis(obj),if obj.Data.has_axis,x=obj.getTraceObject(0);else,x=[];end,end
        function x=get.backannotations(obj),x=obj.Data.backannotations;end
        function x=get.dialect(obj),x=obj.Data.dialect;end
        function x=get.encoding(obj),x=obj.Data.encoding;end
        function x=get.flags(obj),x=obj.Data.flags;end
        function x=get.has_axis(obj),x=obj.Data.has_axis;end
        function x=get.nPoints(obj),x=obj.Data.n_points;end
        function x=get.nVariables(obj),x=obj.Data.n_variables;end
        function x=get.plots(obj)
            x=repmat(obj,1,numel(obj.AllPlots));
            for k=1:numel(obj.AllPlots), x(k).PlotIndex=k; x(k).Data=obj.AllPlots(k); end
        end
        function x=get.raw_params(obj),x=obj.Data.raw_properties;end
        function x=get.raw_type(obj),x=obj.Data.raw_type;end
        function x=get.steps(obj),x=obj.Data.steps;end
        function names=getTraceNames(obj), names=[obj.Data.all_names,obj.Data.alias_names(:)']; end
        function wave=getTrace(obj,reference)
            % Whole trace data (all steps). Names are matched without regard to case.
            if ~isnumeric(reference)
                name=string(reference);
                if ~any(strcmpi(obj.Data.names,name))
                    if any(strcmpi(obj.Data.all_names,name)), wave=obj.readUnloaded(name); return, end
                    wave=obj.evaluateAlias(name); return
                end
            end
            j=obj.traceIndex(reference); wave=obj.Data.values(:,j);
        end
        function trace=getTraceObject(obj,reference)
            if isnumeric(reference)
                if ~isscalar(reference)||~isfinite(reference)||fix(reference)~=reference||reference<0||reference>=numel(obj.Data.all_names)
                    error("ltspice:TraceNotFound","Trace index %s out of range. Valid range is 0 to %d.",string(reference),numel(obj.Data.all_names)-1);
                end
                reference=obj.Data.all_names(double(reference)+1);
            end
            name=string(reference); k=find(strcmpi(obj.Data.all_names,name),1);
            if isempty(k)
                a=find(strcmpi(obj.Data.alias_names,name),1);
                if isempty(a), error("ltspice:TraceNotFound","Trace not found: %s",name); end
                whattype="voltage"; if startsWith(upper(name),"I("), whattype="current"; end
                trace=ltspice.Trace(obj.Data.alias_names(a),obj.evaluateAlias(name),whattype,"double",StepRanges=obj.traceSteps());
                return
            end
            dtype=obj.dtypeOf(k);
            trace=ltspice.Trace(obj.Data.all_names(k),obj.getTrace(obj.Data.all_names(k)),obj.Data.all_types(k),dtype,StepRanges=obj.traceSteps());
        end
        function wave=getWave(obj,reference,step)
            arguments, obj; reference; step (1,1) double {mustBeInteger,mustBeNonnegative}=0; end
            trace=obj.getTraceObject(reference); wave=trace.getWave(step);
        end
        function t=getTime(obj,step)
            if nargin<2,step=0;end
            if ~any(strcmpi(obj.Data.all_names,"time")), error("ltspice:TraceNotFound","Trace not found: time"); end
            t=obj.getWave("time",step);
        end
        function axis=getAxis(obj,step)
            if nargin<2,step=0;end
            if ~obj.Data.has_axis, error("ltspice:NoAxis","This RAW file does not have an axis."); end
            axis=obj.getWave(0,step);
        end
        function answer=isComplex(obj), answer=~isreal(obj.Data.values); end
        function count=getStepCount(obj), count=obj.Data.step_count; end
        function wave=getStep(obj,name,step)
            arguments, obj; name; step (1,1) double {mustBeInteger,mustBePositive}; end
            wave=obj.getWave(name,step-1);
        end
        function n=getLen(obj,step)
            if nargin<2,step=0;end
            if ~obj.Data.has_axis, n=obj.Data.n_points; else, n=numel(obj.getAxis(step)); end
        end
        function n=getNrPlots(obj),n=numel(obj.AllPlots);end
        function name=getPlotName(obj), name=obj.Data.plot_name; end
        function names=getPlotNames(obj), names=[obj.AllPlots.plot_name]; end
        function properties=getRawProperties(obj), properties=obj.Data.raw_properties; end
        function value=getRawProperty(obj,name)
            if nargin<2, value=obj.getRawProperties(); return, end
            keys=fieldnames(obj.Data.raw_properties); match=find(strcmpi(keys,matlab.lang.makeValidName(char(name))),1);
            if isempty(match), error("ltspice:RawPropertyNotFound","RAW property not found: %s. Use one of: %s",name,strjoin(keys,", ")); end
            value=obj.Data.raw_properties.(keys{match});
        end
        function steps=getSteps(obj,varargin)
            % Zero-based steps whose .step values match, e.g. getSteps(R=3000) or getSteps(struct("R",3000)).
            % Without a step table the file has the single step 0.
            if isscalar(varargin)&&isstruct(varargin{1}), c=varargin{1}; else, c=struct(varargin{:}); end
            if isempty(obj.Data.steps), steps=0; return, end
            steps=0:numel(obj.Data.steps)-1;
            names=fieldnames(c); if isempty(names), return, end
            keep=true(size(steps));
            for k=1:numel(steps)
                p=obj.Data.steps(k);
                for j=1:numel(names)
                    keep(k)=keep(k)&&isfield(p,names{j})&&~any(ismissing(p.(names{j})))&&isequal(p.(names{j}),c.(names{j}));
                end
            end
            steps=steps(keep);
        end
        function out=export(obj,columns,step)
            if nargin<2||isempty(columns), columns=cellstr(obj.getTraceNames()); end
            if nargin<3, step=-1; end
            out=struct();
            for k=1:numel(columns)
                key=matlab.lang.makeValidName(char(columns{k}));
                if isequal(step,-1), out.(key)=obj.getTrace(columns{k});
                else, out.(key)=obj.getWave(columns{k},step); end
            end
        end
        function tableData=toTable(obj,columns,step)
            if nargin<2,columns=[];end, if nargin<3,step=-1;end
            values=obj.export(columns,step); tableData=struct2table(values);
        end
        function toCsv(obj,filename,columns,step,options)
            arguments, obj; filename (1,1) string; columns=[]; step=-1; options.Separator (1,1) string=","; end
            writetable(obj.toTable(columns,step),filename,'Delimiter',char(options.Separator));
        end
        function toExcel(obj,filename,columns,step)
            if nargin<3,columns=[];end, if nargin<4,step=-1;end, writetable(obj.toTable(columns,step),filename);
        end
        % spicelib spelling aliases.
        function x=get_trace_names(obj),x=obj.getTraceNames();end
        function x=get_trace(obj,r),x=obj.getTraceObject(r);end
        function x=get_wave(obj,r,s),if nargin<3,s=0;end,x=obj.getWave(r,s);end
        function x=get_axis(obj,s),if nargin<2,s=0;end,x=obj.getAxis(s);end
        function x=get_time_axis(obj,s),if nargin<2,s=0;end,x=obj.getTime(s);end
        function x=get_len(obj,s),if nargin<2,s=0;end,x=obj.getLen(s);end
        function x=get_nr_plots(obj),x=obj.getNrPlots();end
        function x=get_plot_name(obj),x=obj.getPlotName();end
        function x=get_plot_names(obj),x=obj.getPlotNames();end
        function x=get_raw_properties(obj),x=obj.getRawProperties();end
        function x=get_raw_property(obj,n),if nargin<2,x=obj.getRawProperty();else,x=obj.getRawProperty(n);end,end
        function x=get_steps(obj,varargin),x=obj.getSteps(varargin{:});end
        function to_csv(obj,varargin),obj.toCsv(varargin{:});end
        function to_excel(obj,varargin),obj.toExcel(varargin{:});end
        function x=to_dataframe(obj,varargin),x=obj.toTable(varargin{:});end
    end
    methods (Access=private)
        function ranges=traceSteps(obj)
            if obj.Data.has_axis, ranges=obj.Data.step_ranges; else, ranges=zeros(0,2); end
        end
        function dtype=dtypeOf(obj,k)
            j=find(obj.Data.names==obj.Data.all_names(k),1);
            if ~isempty(j), dtype=obj.Data.dtypes(j); return, end
            data=ltspice.readRaw(obj.Path,obj.ReadOptions{:},"TracesToRead",obj.Data.all_names(k));
            plot=data.plots(obj.PlotIndex); dtype=plot.dtypes(plot.names==obj.Data.all_names(k));
        end
        function wave=readUnloaded(obj,name)
            k=find(strcmpi(obj.Data.all_names,name),1);
            data=ltspice.readRaw(obj.Path,obj.ReadOptions{:},"TracesToRead",obj.Data.all_names(k));
            plot=data.plots(obj.PlotIndex); wave=plot.values(:,plot.names==obj.Data.all_names(k));
        end
        function j=traceIndex(obj,reference)
            if isnumeric(reference)
                if ~isscalar(reference)||~isfinite(reference)||fix(reference)~=reference
                    error("ltspice:TraceNotFound", ...
                        "Trace index must be a finite integer scalar.");
                end
                % spicelib integer trace references are zero-based.
                j=find(obj.Data.names==obj.Data.all_names(min(end,max(1,double(reference)+1))),1);
                if reference<0||reference>=numel(obj.Data.all_names), j=[]; end
            else
                j=find(strcmpi(obj.Data.names,string(reference)),1);
            end
            if isempty(j), error("ltspice:TraceNotFound","Trace not found: %s",string(reference)); end
        end
        function wave=evaluateAlias(obj,name)
            index=find(strcmpi(obj.Data.alias_names,string(name)),1);
            if isempty(index)
                error("ltspice:TraceNotFound","Trace not found: %s",name);
            end
            formula=char(obj.Data.alias_formulas(index));
            aliasValues={};
            [pairs,pairMatches]=regexp(formula, ...
                'V\(\s*([^,()]+?)\s*,\s*([^()]+?)\s*\)', ...
                'tokens','match');
            for k=1:numel(pairs)
                aliasValues{end+1}=obj.nodeWave(pairs{k}{1}) ...
                    -obj.nodeWave(pairs{k}{2}); %#ok<AGROW>
                formula=strrep(formula,pairMatches{k}, ...
                    sprintf('x%d',numel(aliasValues)));
            end
            singles=unique(string(regexp(formula,'[VIP]\([^()]+\)', ...
                'match')),'stable');
            for k=1:numel(singles)
                aliasValues{end+1}=obj.getTrace(singles(k)); %#ok<AGROW>
                formula=strrep(formula,char(singles(k)), ...
                    sprintf('x%d',numel(aliasValues)));
            end
            formula=regexprep(formula,'(?i)(\d)(mho|ohm)','$1');
            % .param values stored in the RAW header (QSPICE) are constants of the formula.
            params=fieldnames(obj.Data.spice_params);
            for k=1:numel(params)
                value=localEngineering(obj.Data.spice_params.(params{k}));
                if isfinite(value), formula=regexprep(formula,['(?<![\w.])' params{k} '(?!\w)'],sprintf('(%.17g)',value)); end
            end
            try
                wave=localSafeAliasFormula(formula,aliasValues);
            catch cause
                error("ltspice:AliasEvaluation", ...
                    "Cannot evaluate alias %s: %s",name,cause.message);
            end
            if isscalar(wave)
                wave=repmat(wave,size(obj.Data.values,1),1);
            else
                wave=wave(:);
            end
            if numel(wave)~=size(obj.Data.values,1)
                error("ltspice:AliasEvaluation", ...
                    "Alias %s produced %d values; expected %d.",name, ...
                    numel(wave),size(obj.Data.values,1));
            end
        end
        function wave=nodeWave(obj,node),node=strtrim(string(node));if node=="0",wave=zeros(size(obj.Data.values,1),1);else,wave=obj.getTrace("V("+node+")");end,end
    end
end
function value=localEngineering(text)
s=lower(strtrim(char(string(text)))); tokens=regexp(s,'^([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)(meg|[tgkmunpf]?)','tokens','once');
if isempty(tokens), value=NaN; return, end
value=str2double(tokens{1}); factors=struct('t',1e12,'g',1e9,'meg',1e6,'k',1e3,'m',1e-3,'u',1e-6,'n',1e-9,'p',1e-12,'f',1e-15);
if ~isempty(tokens{2}), value=value*factors.(tokens{2}); end
end

function value=localSafeAliasFormula(formula,aliasValues)
% Evaluate arithmetic aliases without executing arbitrary RAW-file text.
compact=regexprep(char(formula),'\s+','');
tokenPattern='x\d+|pi|e|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?|[()+\-*/^]';
tokens=regexp(compact,tokenPattern,'match');
if isempty(tokens)||~strcmp(strjoin(tokens,''),compact)
    error("ltspice:AliasSyntax", ...
        "Alias contains an unsupported token.");
end
position=1;
value=parseExpression();
if position<=numel(tokens)
    error("ltspice:AliasSyntax","Unexpected token: %s",tokens{position});
end

    function result=parseExpression()
        result=parseTerm();
        while position<=numel(tokens)&&any(strcmp(tokens{position},{'+','-'}))
            operation=tokens{position};position=position+1;rhs=parseTerm();
            if operation=="+",result=result+rhs;else,result=result-rhs;end
        end
    end

    function result=parseTerm()
        result=parsePower();
        while position<=numel(tokens)&&any(strcmp(tokens{position},{'*','/'}))
            operation=tokens{position};position=position+1;rhs=parsePower();
            if operation=="*",result=result.*rhs;else,result=result./rhs;end
        end
    end

    function result=parsePower()
        result=parseUnary();
        if position<=numel(tokens)&&strcmp(tokens{position},'^')
            position=position+1;result=result.^parsePower();
        end
    end

    function result=parseUnary()
        if position<=numel(tokens)&&strcmp(tokens{position},'+')
            position=position+1;result=parseUnary();return
        end
        if position<=numel(tokens)&&strcmp(tokens{position},'-')
            position=position+1;result=-parseUnary();return
        end
        result=parsePrimary();
    end

    function result=parsePrimary()
        if position>numel(tokens)
            error("ltspice:AliasSyntax","Unexpected end of alias.");
        end
        token=tokens{position};position=position+1;
        if strcmp(token,'(')
            result=parseExpression();
            if position>numel(tokens)||~strcmp(tokens{position},')')
                error("ltspice:AliasSyntax","Missing closing parenthesis.");
            end
            position=position+1;return
        end
        if startsWith(token,'x')
            index=str2double(token(2:end));
            if ~isfinite(index)||index<1||index>numel(aliasValues)
                error("ltspice:AliasSyntax","Invalid trace reference.");
            end
            result=aliasValues{index};return
        end
        if strcmp(token,'pi'),result=pi;return,end
        if strcmp(token,'e'),result=exp(1);return,end
        result=str2double(token);
        if ~isfinite(result)
            error("ltspice:AliasSyntax","Invalid numeric literal: %s",token);
        end
    end
end
