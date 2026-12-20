classdef LogReader < handle
    %LOGREADER Read the .meas results, .step parameters and .four tables of an LTspice log.
    %   Measures has one row per value: Name (lower case, as spicelib), Step (1-based run number,
    %   NaN for an unstepped run), Value (double, complex for AC results) and Text (what LTspice
    %   wrote). Besides each measure, the extra columns LTspice writes become measures of their
    %   own: NAME_at for FIND ... AT, NAME_from and NAME_to for intervals.
    %
    %   One deliberate difference from spicelib 1.6.4: for an unstepped WHEN measure LTspice writes
    %   "tup: V(out)=0.5 AT 0.00125". The measure's value is the point where the condition holds
    %   (0.00125), which is what LTspice uses for tup in later expressions and what spicelib itself
    %   returns for a stepped run; spicelib returns the condition's right-hand side (0.5) here.
    %   This reader returns 0.00125 for tup and also gives tup_at.
    properties (SetAccess=private)
        Path (1,1) string
        logname (1,1) string
        Text (1,1) string
        encoding (1,1) string
        Measures table
        StepParameters table
        Fourier struct
    end
    methods
        function obj=LogReader(path,options)
            arguments
                path (1,1) string {mustBeFile}
                options.ReadMeasures (1,1) logical=true
                options.StepSet (1,1) struct=struct()
                options.Encoding (1,1) string="autodetect"
                options.read_measures (1,1) logical=true
                options.step_set (1,1) struct=struct()
                options.encoding (1,1) string="autodetect"
            end
            readMeasures=options.ReadMeasures&&options.read_measures;
            stepSet=options.StepSet; if isempty(fieldnames(stepSet)),stepSet=options.step_set;end
            encodingName=options.Encoding; if encodingName=="autodetect",encodingName=options.encoding;end
            obj.Path=path; obj.logname=path;
            [obj.Text,obj.encoding]=localReadText(path,encodingName);
            obj.StepParameters=localSteps(obj.Text,stepSet);
            obj.Fourier=localFourier(obj.Text,height(obj.StepParameters));
            if readMeasures
                obj.Measures=localMeasures(obj.Text,height(obj.StepParameters)>0);
            else
                obj.Measures=localEmptyMeasures();
            end
        end
        function names=getMeasureNames(obj),names=unique(obj.Measures.Name,"stable");end
        function value=getMeasure(obj,name),value=obj.getMeasureValue(name);end
        function value=getMeasureValue(obj,name,step,varargin)
            % step counts from 0. Without a step a stepped measure needs name-value step conditions
            % that pick exactly one step (spicelib get_measure_value(measure, **kwargs)).
            rows=obj.measureRows(name);
            if nargin<3||isempty(step)
                if ~isempty(varargin)
                    matched=obj.stepsWithConditions(varargin{:});
                    if numel(matched)~=1,error("ltspice:StepConditions","The step conditions match %d steps; exactly one is needed.",numel(matched));end
                    step=matched;
                elseif numel(rows)==1
                    value=obj.Measures.Value(rows);return
                else
                    error("ltspice:StepRequired","Measure %s has a value per step; give the step number.",name);
                end
            end
            value=obj.valueAtStep(rows,step);
        end
        function values=getMeasureValuesAtSteps(obj,name,steps)
            rows=obj.measureRows(name);
            if nargin<3||isempty(steps),values=obj.Measures.Value(rows).';return,end
            values=arrayfun(@(s)obj.valueAtStep(rows,s),steps);
        end
        function texts=getMeasureTextsAtSteps(obj,name,steps)
            % What LTspice wrote for each step, e.g. "failed" where the value is NaN.
            rows=obj.measureRows(name); if nargin<3||isempty(steps),texts=obj.Measures.Text(rows).';return,end
            texts=arrayfun(@(s)obj.Measures.Text(rows(obj.stepIndex(rows,s))),steps);
        end
        function value=avgMeasureValue(obj,name,steps),if nargin<3,steps=[];end,value=mean(obj.getMeasureValuesAtSteps(name,steps));end
        function value=minMeasureValue(obj,name,steps),if nargin<3,steps=[];end,value=min(obj.getMeasureValuesAtSteps(name,steps));end
        function value=maxMeasureValue(obj,name,steps),if nargin<3,steps=[];end,value=max(obj.getMeasureValuesAtSteps(name,steps));end
        function answer=hasSteps(obj),answer=height(obj.StepParameters)>0;end
        function names=getStepVars(obj),names=string(obj.StepParameters.Properties.VariableNames);end
        function steps=stepsWithParameterEqualTo(obj,name,value)
            % 0-based steps whose step variable (or, failing that, measure) equals value.
            name=lower(string(name));
            if ismember(name,obj.getStepVars())
                column=obj.StepParameters.(name);
            elseif ~isempty(obj.measureRowsOrEmpty(name))
                column=obj.Measures.Value(obj.measureRowsOrEmpty(name));
            else
                error("ltspice:StepVariableNotFound","'%s' is not a step variable or measure name.",name);
            end
            if isnumeric(column),target=value;if ~isnumeric(target),target=localNumber(string(target));end,keep=column==target;
            else,keep=strcmpi(string(column),string(value));end
            steps=find(keep(:)).'-1;
        end
        function steps=stepsWithConditions(obj,varargin)
            % Conditions as a struct or name-value pairs; all must hold (spicelib steps_with_conditions).
            if isscalar(varargin)&&isstruct(varargin{1}),conditions=varargin{1};else,conditions=struct(varargin{:});end
            names=fieldnames(conditions);steps=[];
            for k=1:numel(names)
                matched=obj.stepsWithParameterEqualTo(names{k},conditions.(names{k}));
                if k==1,steps=matched;else,steps=intersect(steps,matched,'stable');end
            end
        end
        function obj=obtainAmplitudeAndPhaseFromComplexValues(obj)
            % Adds NAME_mag and NAME_ph (degrees) for every complex measure, as spicelib does.
            names=obj.getMeasureNames();
            for k=1:numel(names)
                rows=obj.measureRows(names(k));
                if ismember(names(k)+"_mag",names)||~any(startsWith(obj.Measures.Text(rows),"(")),continue,end
                values=obj.Measures.Value(rows);steps=obj.Measures.Step(rows);
                magnitude=abs(values);phase=angle(values)*180/pi;
                extra=[table(repmat(names(k)+"_mag",numel(rows),1),steps,complex(magnitude),compose("%.15g",magnitude),'VariableNames',{'Name','Step','Value','Text'});
                       table(repmat(names(k)+"_ph",numel(rows),1),steps,complex(phase),compose("%.15g",phase),'VariableNames',{'Name','Step','Value','Text'})];
                obj.Measures=[obj.Measures;extra];
            end
        end
        function exportData(obj,path,encodingName,appendWithLinePrefix)
            % Tab-separated export with spicelib's layout: step, step variables, then measures.
            % Values are written as LTspice wrote them. A prefix appends a row block to an existing file.
            if nargin<3||strlength(string(encodingName))==0,encodingName="UTF-8";end
            if nargin<4,appendWithLinePrefix=string(missing);end
            names=obj.getMeasureNames();if isempty(names),warning("ltspice:EmptyLog","No measures to export.");return,end
            stepVars=obj.getStepVars();count=max(1,height(obj.StepParameters));
            appending=~ismissing(appendWithLinePrefix);
            lines=strings(0,1);header="step";if appending,header="user info"+char(9)+header;end
            header=join([header,stepVars,names.'],char(9));lines(end+1)=header;
            for s=1:count
                row=string(s);
                for v=stepVars,row(end+1)=string(obj.StepParameters.(v)(s));end %#ok<AGROW>
                for n=names.',rows=obj.measureRows(n);index=obj.stepIndex(rows,s-1);if isempty(index),row(end+1)="";else,row(end+1)=obj.Measures.Text(rows(index));end,end %#ok<AGROW>
                line=join(row,char(9));if appending,line=string(appendWithLinePrefix)+char(9)+line;end
                lines(end+1)=line; %#ok<AGROW>
            end
            if appending,permission='a';else,permission='w';end
            file=fopen(path,permission,'n',char(encodingName));if file<0,error("ltspice:Write","Cannot write %s",path);end
            cleanup=onCleanup(@()fclose(file));fprintf(file,'%s\n',lines);clear cleanup
        end
        function chart=plotHistogram(obj,name,steps,bins,normalized,sigma,titleText,imageFile)
            % Histogram of a measure with spicelib's axis range (mean +/- (sigma+1) std) and, when
            % normalized, the fitted normal density and the +/- sigma band. Needs no toolbox.
            if nargin<3,steps=[];end,if nargin<4||isempty(bins),bins=50;end,if nargin<5||isempty(normalized),normalized=true;end
            if nargin<6||isempty(sigma),sigma=3;end,if nargin<7,titleText="";end,if nargin<8,imageFile="";end
            x=real(obj.getMeasureValuesAtSteps(name,steps));x=x(isfinite(x));mu=mean(x);sd=std(x,1);
            low=min(mu-(sigma+1)*sd,min(x));high=max(mu+(sigma+1)*sd,max(x));
            if normalized,normalization='pdf';else,normalization='count';end
            figureHandle=figure('Visible','off');axesHandle=axes(figureHandle);hold(axesHandle,'on');
            chart=histogram(axesHandle,x,linspace(low,high,bins+1),'Normalization',normalization,'FaceColor',[0 0.5 0],'FaceAlpha',0.75);
            if normalized&&sd>0
                grid=linspace(low,high,200);plot(axesHandle,grid,exp(-0.5*((grid-mu)/sd).^2)/(sd*sqrt(2*pi)),'r--','LineWidth',1);
                limits=ylim(axesHandle);patch(axesHandle,[mu-sigma*sd mu+sigma*sd mu+sigma*sd mu-sigma*sd],[0 0 limits(2) limits(2)],'c','FaceAlpha',0.2,'EdgeColor','none');
                ylabel(axesHandle,'Distribution [Normalised]');
            else
                ylabel(axesHandle,'Distribution');
            end
            xlabel(axesHandle,name);
            if strlength(string(titleText))==0,titleText=sprintf("%s: \\mu=%.3g, \\sigma=%.3g",name,mu,sd);end
            title(axesHandle,titleText);
            if strlength(string(imageFile))>0,exportgraphics(figureHandle,imageFile);end
        end
        % spicelib spelling aliases.
        function x=get_measure_names(obj),x=obj.getMeasureNames();end
        function x=get_measure_value(obj,varargin),x=obj.getMeasureValue(varargin{:});end
        function x=get_measure_values_at_steps(obj,varargin),x=obj.getMeasureValuesAtSteps(varargin{:});end
        function x=avg_measure_value(obj,varargin),x=obj.avgMeasureValue(varargin{:});end
        function x=min_measure_value(obj,varargin),x=obj.minMeasureValue(varargin{:});end
        function x=max_measure_value(obj,varargin),x=obj.maxMeasureValue(varargin{:});end
        function x=has_steps(obj),x=obj.hasSteps();end
        function x=get_step_vars(obj),x=obj.getStepVars();end
        function x=steps_with_conditions(obj,varargin),x=obj.stepsWithConditions(varargin{:});end
        function x=steps_with_parameter_equal_to(obj,varargin),x=obj.stepsWithParameterEqualTo(varargin{:});end
        function export_data(obj,varargin),obj.exportData(varargin{:});end
        function x=obtain_amplitude_and_phase_from_complex_values(obj),x=obj.obtainAmplitudeAndPhaseFromComplexValues();end
        function x=split_complex_values_on_datasets(obj),x=obj.obtainAmplitudeAndPhaseFromComplexValues();end
        function x=plot_histogram(obj,varargin),x=obj.plotHistogram(varargin{:});end
    end
    methods (Access=private)
        function rows=measureRowsOrEmpty(obj,name),rows=find(strcmpi(obj.Measures.Name,string(name)));end
        function rows=measureRows(obj,name)
            rows=obj.measureRowsOrEmpty(name);
            if isempty(rows),error("ltspice:MeasureNotFound","Measure not found: %s",name);end
        end
        function index=stepIndex(obj,rows,step)
            % Position within rows of 0-based step; empty when that step is not in the log.
            numbers=obj.Measures.Step(rows);
            if all(isnan(numbers)),if double(step)==0,index=1;else,index=[];end
            else,index=find(numbers==double(step)+1,1);end
        end
        function value=valueAtStep(obj,rows,step)
            index=obj.stepIndex(rows,step);
            if isempty(index),value=NaN;else,value=obj.Measures.Value(rows(index));end
        end
    end
end

function [text,encodingName]=localReadText(path,encodingName)
% LTspice 24 and later write UTF-8 logs; LTspice XVII writes UTF-16 LE.
fid=fopen(path,'r');bytes=fread(fid,Inf,'*uint8').';fclose(fid);
if encodingName=="autodetect"
    if numel(bytes)>=2&&bytes(1)==255&&bytes(2)==254,encodingName="UTF-16LE";bytes=bytes(3:end);
    elseif numel(bytes)>=2&&nnz(bytes(2:2:min(end,512))==0)>0.4*numel(bytes(2:2:min(end,512))),encodingName="UTF-16LE";
    elseif numel(bytes)>=3&&isequal(bytes(1:3),uint8([239 187 191])),encodingName="UTF-8";bytes=bytes(4:end);
    else,encodingName="UTF-8";end
end
text=string(native2unicode(bytes,char(encodingName)));
end

function out=localEmptyMeasures()
out=table(strings(0,1),zeros(0,1),complex(zeros(0,1)),strings(0,1),'VariableNames',{'Name','Step','Value','Text'});
end

function value=localNumber(text)
% A number, an LTspice complex "(mag[dB],phase[deg])" or "(re,im)", or NaN for anything else.
text=strtrim(string(text));
tokens=regexp(text,'^\((?<a>[^,]*?)(?<db>dB)?,(?<b>[^)]*?)(?<deg>°)?\)$','names','once');
if ~isempty(tokens)
    a=str2double(tokens.a);b=str2double(tokens.b);
    if strlength(tokens.deg)==0,value=complex(a,b);return,end
    if strlength(tokens.db)>0,a=10^(a/20);end
    value=a*complex(cosd(b),sind(b));return
end
value=str2double(text);
end

function out=localMeasures(text,stepped)
names=strings(0,1);steps=zeros(0,1);values=complex(zeros(0,1));texts=strings(0,1);
    function add(name,step,raw,value)
        names(end+1,1)=lower(string(name));steps(end+1,1)=step;texts(end+1,1)=string(raw);
        if nargin<4,value=localNumber(raw);end
        values(end+1,1)=value;
    end
lines=splitlines(text);
measurementStart=find(startsWith(lines,"Measurement:"),1);
if isempty(measurementStart),measurementStart=numel(lines)+1;end
if ~stepped
    % "name: expr=value", "name: expr=value at X" (FIND), "name: expr=value AT X" (WHEN),
    % "name: expr=value FROM A TO B", and "name=value FROM A TO B". Header lines such as
    % "tnom = 27" have spaces around "=" and are not measures.
    % (MATLAB regexp drops an alternation whose branches both hold named groups, so the tail
    % after the value is matched separately.)
    pattern='^(?<name>[A-Za-z_]\w*)(?::\s[^=]*)?=(?<value>\([^)]*\)|\S+)(?<rest>.*)$';
    for k=1:measurementStart-1
        m=regexp(strtrim(lines(k)),pattern,'names','once');
        if isempty(m),continue,end
        interval=regexp(m.rest,'^\s+FROM\s+(\S+)\s+TO\s+(\S+)\s*$','tokens','once');
        point=regexp(m.rest,'^\s+(at|AT)\s+(\S+)\s*$','tokens','once');
        if ~isempty(interval)
            add(m.name,NaN,m.value);add(m.name+"_from",NaN,interval{1});add(m.name+"_to",NaN,interval{2});
        elseif ~isempty(point)
            if string(point{1})=="AT",add(m.name,NaN,point{2});else,add(m.name,NaN,m.value);end
            add(m.name+"_at",NaN,point{2});
        else
            add(m.name,NaN,m.value);
        end
    end
end
% Step tables: "Measurement: name", a header "step<TAB>expr[<TAB>at | <TAB>FROM<TAB>TO]",
% then one row per step; a step without a value reads "failed" and is kept as NaN.
k=measurementStart;
while k<=numel(lines)
    if startsWith(lines(k),"Measurement:")
        name=strtrim(extractAfter(lines(k),"Measurement:"));headers=name;k=k+1;
        while k<=numel(lines)&&~startsWith(lines(k),"Measurement:")
            tokens=split(lines(k),char(9));
            if numel(tokens)>=2&&~isempty(regexp(tokens(1),'^\s*\d+\s*$','once'))
                for j=2:min(numel(tokens),numel(headers)+1),add(headers(j-1),str2double(tokens(1)),strtrim(tokens(j)));end
            elseif numel(tokens)>=2&&strtrim(tokens(1))=="step"
                extra=strtrim(tokens(3:end)).';
                for j=1:numel(extra),if any(strcmpi(extra(j),["at","from","to"])),extra(j)=name+"_"+lower(extra(j));end,end
                headers=[name,extra];
            end
            k=k+1;
        end
    else
        k=k+1;
    end
end
out=table(names,steps,values,texts,'VariableNames',{'Name','Step','Value','Text'});
end

function out=localSteps(text,stepSet)
% One row per ".step a=1 b=2" line; names lower case as spicelib. StepSet (a struct of
% equal-length vectors, spicelib step_set) supplies the steps when the log has none (.mout files).
tokens=regexp(text,'(?m)^\.step\s+([^\r\n]+)','tokens');
if isempty(tokens)
    names=fieldnames(stepSet);out=table();
    for j=1:numel(names),out.(lower(names{j}))=stepSet.(names{j})(:);end
    return
end
rows=cell(numel(tokens),1);allNames=strings(0,1);
for k=1:numel(tokens)
    pairs=regexp(tokens{k}{1},'([A-Za-z_]\w*)=(\S+)','tokens');row=struct();
    for j=1:numel(pairs)
        key=lower(pairs{j}{1});number=localNumber(pairs{j}{2});
        if isfinite(number),row.(key)=number;else,row.(key)=string(pairs{j}{2});end
        allNames(end+1)=key; %#ok<AGROW>
    end
    rows{k}=row;
end
allNames=unique(allNames,'stable');out=table();
for j=1:numel(allNames)
    column=cellfun(@(r)localField(r,allNames(j)),rows,'UniformOutput',false);
    if all(cellfun(@isnumeric,column)),out.(allNames(j))=cell2mat(column);else,out.(allNames(j))=string(column);end
end
end

function value=localField(row,name)
if isfield(row,name),value=row.(name);else,value=NaN;end
end

function out=localFourier(text,stepCount)
% "Fourier components of V(out)" blocks: N-Period, DC component, the harmonic table, and the
% partial and total harmonic distortion in percent. Step is 0-based, -1 for an unstepped run.
out=struct('signal',{},'n_periods',{},'dc_component',{},'thd',{},'phd',{},'step',{},'harmonics',{});
lines=splitlines(text);stepNumber=-1;k=1;seen=0;
while k<=numel(lines)
    line=lines(k);
    if startsWith(line,".step"),seen=seen+1;stepNumber=seen-1;end
    if startsWith(line,"Fourier components of")
        entry=struct('signal',strtrim(extractAfter(line,"Fourier components of")),'n_periods',NaN,'dc_component',NaN,'thd',NaN,'phd',NaN,'step',stepNumber,'harmonics',table());
        k=k+1;
        while k<=numel(lines)&&~startsWith(lines(k),"Harmonic")
            if startsWith(lines(k),"N-Period"),p=strtrim(extractAfter(lines(k),"="));if p=="all",entry.n_periods=-1;else,entry.n_periods=str2double(p);end,end
            if startsWith(lines(k),"DC component:"),entry.dc_component=str2double(extractAfter(lines(k),":"));end
            k=k+1;
        end
        k=k+2;rows=zeros(0,6);
        while k<=numel(lines)&&strlength(strtrim(lines(k)))>0
            if startsWith(lines(k),"Total Harmonic"),entry.thd=str2double(regexp(lines(k),'[-+0-9.eE]+(?=%)','match','once'));
            elseif startsWith(lines(k),"Partial Harmonic"),entry.phd=str2double(regexp(lines(k),'[-+0-9.eE]+(?=%)','match','once'));
            else,rows(end+1,:)=str2double(strtrim(erase(split(lines(k),char(9)),"°"))).'; %#ok<AGROW>
            end
            k=k+1;
        end
        entry.harmonics=array2table(rows,'VariableNames',{'harmonic_number','frequency','fourier_component','normalized_component','phase','normalized_phase'});
        if stepCount==0,entry.step=-1;end
        out(end+1)=entry; %#ok<AGROW>
    else
        k=k+1;
    end
end
end
