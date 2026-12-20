classdef SpiceEditor < handle
    %SPICEEDITOR Edit LTspice netlists with the spicelib 1.6.4 SpiceEditor API.
    %   Every mutating call is recorded in NetlistUpdates with spicelib's
    %   names and UpdateType values. Components inside subcircuit
    %   instances are addressed as "XU1:R1" (or "XU1:XU2:R1"); the first
    %   change made through an instance clones the subcircuit as
    %   "<model>_<instance>", points the instance at the clone and writes
    %   the clone just before .end, as spicelib does. getSubcircuit and
    %   getSubcircuitNamed return SpiceCircuit views whose edits land in
    %   this netlist; a subcircuit that comes from a library is read-only
    %   through getSubcircuitNamed and is edited through an instance.
    properties (SetAccess=protected)
        SourcePath (1,1) string=""
        LibraryPaths (1,:) string=strings(1,0)
        CircuitName (1,1) string=""
        LineEnding (1,1) string=newline
        Encoding (1,1) string="UTF-8"
        NetlistUpdates struct=struct('Name',{},'Value',{},'Type',{})
        UpdatePermission (1,1) string="Initializing"
    end
    properties (Dependent)
        Text
        circuit_file
        custom_lib_paths
        simulator_lib_paths
        editor
        was_modified
        netlist_updates
    end
    properties (Access=protected)
        TextStore (1,1) string=""
        HasBom (1,1) logical=false
        SimulatorPaths (1,:) string=strings(1,0)
        SimulatorPathsSet (1,1) logical=false
        Parent=[]
        Scope (1,1) string=""          % "", "instance" or "named"
        ScopeName (1,1) string=""      % instance reference or definition name
        LibraryText (1,1) string=""    % definition text of a library view
        LibraryPath (1,1) string=""
        Modified (1,1) logical=false
        DefinitionOriginals struct=struct('Key',{},'Text',{})
    end
    methods
        function obj=SpiceEditor(path,encoding)
            arguments, path (1,1) string="", encoding (1,1) string="autodetect", end
            % An empty path makes an empty editor, used for views and clones.
            if strlength(path)>0, obj.loadFile(path,encoding); end
        end
        % ---------------------------------------------------------------- properties
        function value=get.Text(obj)
            switch obj.Scope
                case "instance", value=obj.Parent.instanceBlockText(obj.ScopeName);
                case "named"
                    if strlength(obj.LibraryPath)>0, value=obj.LibraryText;
                    else, value=obj.Parent.definitionBlock(obj.ScopeName); end
                otherwise, value=obj.TextStore;
            end
        end
        function set.Text(obj,value)
            value=string(value);
            switch obj.Scope
                case "instance", obj.Parent.writeInstanceBlock(obj.ScopeName,value); %#ok<MCSUP>
                case "named"
                    if strlength(obj.LibraryPath)>0, obj.readOnlyError(); end %#ok<MCSUP>
                    obj.Parent.writeDefinitionBlock(obj.ScopeName,value,obj.pathKey()); %#ok<MCSUP>
                otherwise, obj.TextStore=value; %#ok<MCSUP>
            end
        end
        function value=get.circuit_file(obj), value=obj.editor.SourcePath; end
        function value=get.custom_lib_paths(obj), value=obj.editor.LibraryPaths; end
        function value=get.simulator_lib_paths(obj), value=obj.editor.simulatorLibraryPaths(); end
        function value=get.editor(obj)
            value=obj; while ~isempty(value.Parent), value=value.Parent; end
        end
        function value=get.was_modified(obj), value=obj.wasModified(); end
        function value=get.netlist_updates(obj), value=obj.editor.NetlistUpdates; end
        function value=circuitFile(obj), value=obj.circuit_file; end
        function value=simulatorLibPaths(obj), value=obj.simulator_lib_paths; end
        function value=customLibPaths(obj), value=obj.custom_lib_paths; end
        function value=wasModified(obj)
            switch obj.Scope
                case "instance", value=obj.Parent.cloneActive(obj.ScopeName);
                case "named", value=strlength(obj.LibraryPath)==0&&any(string({obj.editor.DefinitionOriginals.Key})==obj.pathKey());
                otherwise, value=obj.Modified;
            end
        end
        % ---------------------------------------------------------------- update protocol
        function permission=beginUpdate(obj)
            % spicelib UpdatePermission: "Initializing", "Inform" or "Deny".
            if obj.Scope=="named"&&strlength(obj.LibraryPath)>0, permission="Deny";
            elseif ~isempty(obj.Parent), permission=obj.Parent.beginUpdate();
            else, permission=obj.UpdatePermission; end
        end
        function endUpdate(obj,name,value,updateType)
            obj.recordUpdate(string(name),value,string(updateType));
        end
        function answer=isReadOnly(obj), answer=obj.beginUpdate()=="Deny"; end
        % ---------------------------------------------------------------- parameters
        function setParameter(obj,name,value)
            % value [] removes the parameter; an unknown name is added as .PARAM.
            arguments, obj; name (1,1) string; value, end
            if contains(name,":"), [target,local]=obj.resolveReference(name); target.setParameter(local,value); return, end
            obj.requireWritable();
            [index,extent,lines]=obj.findParameter(name,false);
            if isempty(value)&&~ischar(value)&&~isstring(value)
                if isempty(index), error("ltspice:ParameterNotFound","Parameter not found: %s",name); end
                line=char(lines(index)); line(extent(1):extent(2))=[]; line=regexprep(line,'\s{2,}',' ');
                if isempty(regexp(line,'(?i)^\s*\.param\s+[A-Za-z_]\w*\s*=','once')), line='* SpiceEditor removed empty .PARAM line'; end
                lines(index)=string(strtrim(line)); obj.Text=join(lines,obj.LineEnding);
                obj.recordUpdate(name,"","DeleteParameter"); return
            end
            v=ltspice.SpiceEditor.formatValue(value);
            if isempty(index)
                lines=obj.insertLines(lines,".PARAM "+name+"="+v+"  ; Batch instruction",true);obj.Text=join(lines,obj.LineEnding);
                obj.recordUpdate(name,v,"AddParameter"); return
            end
            line=char(lines(index)); valueExtent=extent(3:4);
            lines(index)=string([line(1:valueExtent(1)-1),char(v),line(valueExtent(2)+1:end)]); obj.Text=join(lines,obj.LineEnding);
            obj.recordUpdate(name,v,"UpdateParameter");
        end
        function value=getParameter(obj,name)
            if contains(name,":"), [target,local]=obj.resolveReference(name); value=target.getParameter(local); return, end
            [index,extent,lines]=obj.findParameter(name,true); line=char(lines(index)); value=string(line(extent(3):extent(4)));
        end
        function names=getAllParameterNames(obj)
            % spicelib: upper-case names of every .PARAM in this scope, sorted.
            lines=splitlines(obj.Text); topMask=obj.lineScopes(lines); names=strings(0,1);
            for k=2:numel(lines)
                if ~topMask(k)||isempty(regexp(lines(k),'(?i)^\s*\.param\s','once')),continue,end
                t=regexp(char(lines(k)),'([A-Za-z_]\w*)\s*=\s*(\{[^\}]*\}|"[^"]*"|[^\s;]+)','tokens');
                for j=1:numel(t),names(end+1,1)=upper(string(t{j}{1}));end %#ok<AGROW>
            end
            names=sort(names);
        end
        function setParameters(obj,varargin),values=localPairs(varargin);names=fieldnames(values);for k=1:numel(names),obj.setParameter(names{k},values.(names{k}));end,end
        % ---------------------------------------------------------------- components
        function references=getComponents(obj,prefixes)
            if nargin<2,prefixes="*";end
            lines=splitlines(obj.Text); topMask=obj.lineScopes(lines); references=strings(0,1);
            for k=2:numel(lines)
                if ~topMask(k),continue,end
                s=strtrim(lines(k));if strlength(s)==0||startsWith(s,[".";"*";";";"+"]),continue,end
                r=extractBefore(s+" "," ");designator=upper(extractBetween(r,1,1));if isempty(regexp(char(designator),'^[A-Z]$','once')),continue,end
                if all(string(prefixes)=="*")||any(startsWith(designator,upper(string(prefixes)))),references(end+1,1)=r;end %#ok<AGROW>
            end
        end
        function value=getComponentValue(obj,reference)
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); value=target.getComponentValue(local); return, end
            [parts,valueIndex]=obj.componentTokens(reference);value=parts(valueIndex);
        end
        function value=getComponentFloatValue(obj,reference),value=localEngineeringNumber(obj.getComponentValue(reference));end
        function nodes=getComponentNodes(obj,reference)
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); nodes=target.getComponentNodes(local); return, end
            [parts,valueIndex]=obj.componentTokens(reference);if valueIndex<=2,nodes=strings(0,1);else,nodes=parts(2:valueIndex-1)';end
        end
        function component=getComponent(obj,reference)
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); component=target.getComponent(local); component.reference=string(reference); return, end
            [~,~,line]=obj.componentSpan(reference);
            component=struct('reference',extractBefore(strtrim(line)+" "," "),'nodes',obj.getComponentNodes(reference),'value',obj.getComponentValue(reference),'parameters',obj.getComponentParameters(reference),'line',line);
        end
        function setComponentValue(obj,reference,value)
            arguments, obj; reference (1,1) string; value, end
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); target.setComponentValue(local,value); return, end
            obj.requireWritable();
            v=ltspice.SpiceEditor.formatValue(value);
            if startsWith(upper(strtrim(reference)),"X"), obj.discardClone(reference); end
            [parts,valueIndex,index,stop,lines]=obj.componentTokens(reference);parts(valueIndex)=v;
            obj.Text=join(localReplaceSpan(lines,index,stop,join(parts," ")),obj.LineEnding);
            obj.recordUpdate(parts(1),v,"UpdateComponentValue");
        end
        function setComponentValues(obj,varargin),values=localPairs(varargin);names=fieldnames(values);for k=1:numel(names),obj.setComponentValue(names{k},values.(names{k}));end,end
        function setElementModel(obj,reference,model),obj.setComponentValue(reference,model);end
        function value=getComponentAttribute(obj,reference,attribute)
            % spicelib component attributes: "value" or a component parameter.
            if any(strcmpi(attribute,["value","Value"])), value=obj.getComponentValue(reference); return, end
            parameters=obj.getComponentParameters(reference); key=localParameterKey(parameters,attribute);
            if key=="", error("ltspice:AttributeNotFound","Component %s has no attribute %s",reference,attribute); end
            value=parameters.(key);
        end
        function setComponentAttribute(obj,reference,attribute,value)
            if any(strcmpi(attribute,["value","Value"])), obj.setComponentValue(reference,value); return, end
            obj.setComponentParameters(reference,struct(char(attribute),{value}));
        end
        function parameters=getComponentParameters(obj,reference)
            % Component parameters (key=value), plus Value as spicelib returns it.
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); parameters=target.getComponentParameters(local); return, end
            [parts,valueIndex]=obj.componentTokens(reference); parameters=struct();
            for k=valueIndex+1:numel(parts)
                t=regexp(char(parts(k)),'^([A-Za-z_]\w*)=(.*)$','tokens','once');
                if ~isempty(t),parameters.(matlab.lang.makeValidName(t{1}))=string(t{2});end
            end
            parameters.Value=parts(valueIndex);
        end
        function setComponentParameters(obj,reference,varargin)
            % setComponentParameters(REF, STRUCT) or (REF, NAME, VALUE, ...). VALUE [] removes it.
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); target.setComponentParameters(local,varargin{:}); return, end
            obj.requireWritable(); values=localPairs(varargin); names=fieldnames(values);
            for k=1:numel(names)
                [parts,valueIndex,index,stop,lines]=obj.componentTokens(reference); name=string(names{k}); value=values.(names{k});
                found=0; for j=valueIndex+1:numel(parts), if ~isempty(regexpi(parts(j),"^"+regexptranslate('escape',char(name))+"=",'once')), found=j; break, end, end
                if isempty(value)&&~ischar(value)&&~isstring(value)
                    if found==0, continue, end
                    parts(found)=[]; type="DeleteComponentParameter"; recorded="";
                else
                    recorded=ltspice.SpiceEditor.formatValue(value);
                    if found==0, parts(end+1)=name+"="+recorded; type="AddComponentParameter"; %#ok<AGROW>
                    else, parts(found)=extractBefore(parts(found),"=")+"="+recorded; type="UpdateComponentParameter"; end
                end
                obj.Text=join(localReplaceSpan(lines,index,stop,join(parts," ")),obj.LineEnding);
                obj.recordUpdate(parts(1)+":"+name,recorded,type);
            end
        end
        function removeComponent(obj,reference)
            if contains(reference,":"), [target,local]=obj.resolveReference(reference); target.removeComponent(local); return, end
            obj.requireWritable();
            if startsWith(upper(strtrim(reference)),"X"), obj.discardClone(reference); end
            [index,stop,line,lines]=obj.componentSpan(reference);lines(index:stop)=[];obj.Text=join(lines,obj.LineEnding);
            obj.recordUpdate(extractBefore(strtrim(line)+" "," "),"delete","DeleteComponent");
        end
        function addComponent(obj,reference,nodes,value,parameters,options)
            % Adds a component before .backanno/.end, or replaces one that exists (spicelib).
            arguments,obj;reference (1,1) string;nodes (:,1) string;value;parameters (1,1) struct=struct();options.InsertBefore (1,1) string="";options.InsertAfter (1,1) string="";end
            obj.requireWritable(); v=ltspice.SpiceEditor.formatValue(value);
            line=reference+" "+join([nodes;v]," ");names=fieldnames(parameters);
            for k=1:numel(names),line=line+" "+names{k}+"="+ltspice.SpiceEditor.formatValue(parameters.(names{k}));end
            if any(strcmpi(obj.getComponents(),reference))
                [index,stop,~,lines]=obj.componentSpan(reference);lines=localReplaceSpan(lines,index,stop,line);
            elseif strlength(options.InsertBefore)>0
                [index,~,~,lines]=obj.componentSpan(options.InsertBefore);lines=[lines(1:index-1);line;lines(index:end)];
            elseif strlength(options.InsertAfter)>0
                [~,stop,~,lines]=obj.componentSpan(options.InsertAfter);lines=[lines(1:stop);line;lines(stop+1:end)];
            else
                lines=obj.insertLines(splitlines(obj.Text),line,true);
            end
            obj.Text=join(lines,obj.LineEnding);obj.recordUpdate(reference,v,"AddComponent");
        end
        function nodes=getAllNodes(obj)
            references=obj.getComponents();nodes=strings(0,1);
            for k=1:numel(references),nodes=[nodes;obj.getComponentNodes(references(k))];end %#ok<AGROW>
            nodes=unique(nodes,'stable');
        end
        % ---------------------------------------------------------------- instructions
        function addInstruction(obj,instruction)
            % spicelib: .ac/.dc/.tran/.noise/.tf replace the analysis already present,
            % .param must go through setParameter, a duplicate line is ignored.
            arguments, obj; instruction (1,1) string, end
            obj.requireWritable(); instruction=strip(instruction,'right'); cmd=upper(extractBefore(strtrim(instruction)+" "," "));
            isUnique=ismember(cmd,[".AC",".DC",".TRAN",".NOISE",".TF"]); lines=splitlines(obj.Text);
            if cmd==".PARAM", error("ltspice:ParameterInstruction","Add .param through setParameter."); end
            if isUnique&&obj.Scope~="", error("ltspice:SubcircuitInstruction","Simulation directive %s cannot be set inside a subcircuit.",cmd); end
            if isUnique
                current=find(ismember(upper(extractBefore(strtrim(lines)+" "," ")),[".AC",".DC",".TRAN",".NOISE",".TF"]));current(current==1)=[];
                if ~isempty(current)
                    lines(current(1))=instruction;obj.Text=join(lines,obj.LineEnding);obj.recordUpdate("INSTRUCTION",strtrim(instruction),"UpdateInstruction");return
                end
            end
            if any(strtrim(lines(2:end))==strtrim(instruction)), warning("ltspice:DuplicateInstruction","Instruction already present: %s",strtrim(instruction)); return, end
            lines=obj.insertLines(lines,splitlines(instruction),true);obj.Text=join(lines,obj.LineEnding);
            obj.recordUpdate("INSTRUCTION",strtrim(instruction),"AddInstruction");
        end
        function addInstructions(obj,varargin),for k=1:numel(varargin),obj.addInstruction(string(varargin{k}));end,end
        function removed=removeInstruction(obj,instruction)
            % Removes the first line (or block of lines) equal to INSTRUCTION after trimming.
            obj.requireWritable(); lines=splitlines(obj.Text); target=strtrim(splitlines(strtrim(string(instruction)))); n=numel(target); removed=false;
            for k=2:numel(lines)-n+1
                if isequal(strtrim(lines(k:k+n-1)),target)
                    lines(k:k+n-1)=[];obj.Text=join(lines,obj.LineEnding);removed=true;
                    obj.recordUpdate("INSTRUCTION",join(target,"\n"),"DeleteInstruction");return
                end
            end
        end
        function removed=removeXInstruction(obj,pattern)
            % Removes every line that matches the case-insensitive regular expression at its start.
            obj.requireWritable(); lines=splitlines(obj.Text); keep=true(size(lines)); removed=false;
            for k=2:numel(lines)
                if ~isempty(regexpi(char(strtrim(lines(k))),['^(?:',char(pattern),')'],'once'))&&isempty(regexpi(char(strtrim(lines(k))),'^\.(end|ends|subckt)(?:\s|$)','once'))
                    keep(k)=false;removed=true;obj.recordUpdate("INSTRUCTION",strtrim(lines(k)),"DeleteInstruction");
                end
            end
            if removed,obj.Text=join(lines(keep),obj.LineEnding);end
        end
        function lineClass=classForInstruction(~,instruction,cmd)
            % spicelib's primitive class for a netlist line, as a class name.
            if nargin<3||strlength(string(cmd))==0,cmd=upper(extractBefore(strtrim(string(instruction))+" "," "));end
            cmd=upper(string(cmd));
            if cmd==".CONTROL",lineClass="ControlEditor";elseif startsWith(cmd,".INC"),lineClass="IncludeFile";
            elseif ~isempty(regexp(char(cmd),'^[A-Z]','once')),lineClass="SpiceComponent";elseif startsWith(cmd,"."),lineClass="Primitive";
            else,lineClass="str";end
        end
        function sections=getControlSections(obj),sections=string(regexp(obj.Text,'(?ims)^\s*\.control\s*$.*?^\s*\.endc\s*$','match'))';end
        function addControlSection(obj,instruction)
            instruction=strtrim(string(instruction));
            if ~startsWith(upper(instruction),".CONTROL")||~endsWith(upper(instruction),".ENDC"),error("ltspice:ControlSection","A control section must start with .control and end with .endc.");end
            obj.addInstruction(instruction);
        end
        function removed=removeControlSection(obj,index)
            % INDEX counts from 0, as in spicelib.
            if nargin<2,index=0;end
            obj.requireWritable(); sections=obj.getControlSections();
            if index<0||index>=numel(sections),error("ltspice:ControlSectionIndex","Control section index out of range: %d",index);end
            obj.Text=replace(obj.Text,sections(index+1)+obj.LineEnding,"");
            if contains(obj.Text,sections(index+1)),obj.Text=replace(obj.Text,sections(index+1),"");end
            obj.recordUpdate("INSTRUCTION",replace(replace(sections(index+1),sprintf('\r'),"\r"),newline,"\n"),"DeleteInstruction");removed=true;
        end
        % ---------------------------------------------------------------- subcircuits
        function names=getSubcircuitNames(obj)
            lines=splitlines(obj.Text);definitions=obj.subcircuitDefinitions(lines,2);
            if isempty(definitions),names=strings(0,1);return,end
            names=[definitions([definitions.depth]==1).name]';
        end
        function circuit=getSubcircuit(obj,instanceName)
            % A SpiceCircuit view of the subcircuit an X instance uses; its edits clone it for that instance.
            instanceName=string(instanceName);
            if contains(instanceName,":"), [target,local]=obj.resolveReference(instanceName); circuit=target.getSubcircuit(local); return, end
            [~,~,line]=obj.componentSpan(instanceName);reference=extractBefore(strtrim(line)+" "," ");
            if ~startsWith(upper(reference),"X"),error("ltspice:NotSubcircuitInstance","%s is not a subcircuit instance.",reference);end
            model=obj.instanceModel(reference);
            if strlength(obj.subcircuitSource(model))==0,error("ltspice:SubcircuitNotFound","Subcircuit not found: %s",model);end
            circuit=obj.makeView("instance",reference);
        end
        function circuit=getSubcircuitNamed(obj,name)
            % A view of a definition: editable when it is in this netlist, read-only from a library. [] when absent.
            name=string(name); lines=splitlines(obj.Text); definitions=obj.subcircuitDefinitions(lines,2);
            if ~isempty(definitions)
                matches=find(strcmpi([definitions.name],name)&[definitions.depth]==1);
                if numel(matches)>1,error("ltspice:AmbiguousSubcircuit","Subcircuit is defined more than once: %s",name);end
                if ~isempty(matches),circuit=obj.makeView("named",definitions(matches).name);return,end
            end
            if ~isempty(obj.Parent),circuit=obj.Parent.getSubcircuitNamed(name);return,end
            circuit=obj.findSubcktInIncludedLibs(name);
        end
        function circuits=modifiedSubcircuits(obj)
            circuits={};references=obj.getComponents("X");
            for k=1:numel(references),if obj.cloneActive(references(k)),circuits{end+1}=obj.makeView("instance",references(k));end,end %#ok<AGROW>
        end
        function circuit=findSubcktInIncludedLibs(obj,name)
            % Searches the files named by .lib/.include in this netlist (and their includes).
            circuit=[]; visited=strings(0,1); queue=obj.includedFiles(splitlines(obj.editor.Text),true);
            while ~isempty(queue)
                path=queue(1);queue(1)=[];if any(strcmpi(visited,path)),continue,end,visited(end+1)=path; %#ok<AGROW>
                [text,~]=localReadText(path); found=obj.libraryView(text,path,name);
                if ~isempty(found),circuit=found;return,end
                queue=[queue;obj.includedFiles(splitlines(text),false)]; %#ok<AGROW>
            end
        end
        function circuit=findSubcktInLib(obj,library,name)
            path=obj.findLibrary(library);if strlength(path)==0,error("ltspice:LibraryNotFound","Library not found: %s",library);end
            [text,~]=localReadText(path);circuit=obj.libraryView(text,path,name);
        end
        function value=name(obj)
            if obj.Scope=="", value=obj.CircuitName; return, end
            lines=splitlines(obj.Text); t=regexp(char(lines(1)),'(?i)^\s*\.subckt\s+(\S+)','tokens','once'); value=string(t{1});
        end
        function setname(obj,value)
            value=string(value);
            switch obj.Scope
                case "", obj.CircuitName=value;
                case "named"
                    lines=splitlines(obj.Text);lines(1)=localRenameSubckt(lines(1),value);obj.Text=join(lines,obj.LineEnding);obj.ScopeName=value;
                otherwise
                    obj.Parent.renameClone(obj.ScopeName,value);
            end
        end
        % ---------------------------------------------------------------- library paths
        function setCustomLibraryPaths(obj,varargin)
            % Replaces the custom search paths with the existing folders given (spicelib).
            paths=strings(1,0);
            for item=varargin, for p=string(item{1}(:)')
                p=localExpandHome(p); if isfolder(p),paths(end+1)=p;else,warning("ltspice:LibraryPath","Cannot add library path %s: it does not exist.",p);end %#ok<AGROW>
            end, end
            obj.editor.LibraryPaths=paths;
        end
        function addLibrarySearchPaths(obj,varargin),obj.setCustomLibraryPaths(varargin{:});end
        function prepareForSimulator(obj,simulator)
            if nargin<2||isempty(simulator),error("ltspice:SimulatorRequired","prepareForSimulator needs a simulator.");end
            top=obj.editor;top.SimulatorPaths=localDefaultLibraryPaths();top.SimulatorPathsSet=true;
        end
        function path=findLibrary(obj,name)
            name=string(strip(strip(string(name)),'both','"'));path="";
            if isfile(name)&&(startsWith(name,["/","\"])||~isempty(regexp(char(name),'^[A-Za-z]:','once'))),path=name;return,end
            top=obj.editor;containers=[string(fileparts(top.SourcePath)),top.LibraryPaths,top.simulatorLibraryPaths()];containers(containers=="")=[];
            for c=containers,candidate=fullfile(c,name);if isfile(candidate),path=string(candidate);return,end,end
        end
        % ---------------------------------------------------------------- whole-netlist operations
        function cloned=clone(obj,options)
            % An independent copy; edits to it do not reach this netlist.
            arguments,obj;options.NewName (1,1) string="";end
            cloned=feval(class(obj));top=obj.editor;
            cloned.SourcePath=top.SourcePath;cloned.LibraryPaths=top.LibraryPaths;cloned.LineEnding=obj.LineEnding;cloned.Encoding=top.Encoding;
            cloned.TextStore=obj.Text;cloned.CircuitName=obj.name();cloned.UpdatePermission="Inform";
            if strlength(options.NewName)>0
                if obj.Scope=="",cloned.CircuitName=options.NewName;
                else,lines=splitlines(cloned.TextStore);lines(1)=localRenameSubckt(lines(1),options.NewName);cloned.TextStore=join(lines,obj.LineEnding);cloned.CircuitName=options.NewName;end
            end
        end
        function answer=resetNetlist(obj)
            % Reverts every change: reloads the file and clears NetlistUpdates.
            switch obj.Scope
                case "instance", obj.Parent.discardClone(obj.ScopeName);
                case "named"
                    top=obj.editor;key=obj.pathKey();row=find(string({top.DefinitionOriginals.Key})==key,1);
                    if ~isempty(row),original=top.DefinitionOriginals(row).Text;obj.Parent.writeDefinitionBlock(obj.ScopeName,original,"");top.DefinitionOriginals(row)=[];end
                otherwise
                    if strlength(obj.SourcePath)>0,obj.loadFile(obj.SourcePath,obj.Encoding);end
                    obj.NetlistUpdates=obj.NetlistUpdates([]);obj.Modified=false;obj.DefinitionOriginals=obj.DefinitionOriginals([]);obj.UpdatePermission="Inform";
            end
            answer=true;
        end
        function task=run(obj,options)
            % Runs this netlist through ltspice.SimRunner (spicelib SpiceEditor.run).
            arguments,obj;options.WaitResource (1,1) logical=true;options.Callback=[];options.Timeout double=[];options.RunFilename (1,1) string="";options.Simulator=[];end
            runner=ltspice.SimRunner();if ~isempty(options.Simulator),runner.setSimulator(options.Simulator);end
            args={'WaitResource',options.WaitResource,'Callback',options.Callback};
            if ~isempty(options.Timeout),args=[args,{'Timeout',options.Timeout}];end
            if strlength(options.RunFilename)>0,args=[args,{'RunFilename',options.RunFilename}];end
            task=runner.run(obj.editor,args{:});
        end
        function saveAs(obj,path)
            arguments, obj; path (1,1) string, end
            folder=fileparts(path); if strlength(folder)>0 && ~isfolder(folder), mkdir(folder); end
            text=obj.Text;
            if obj.Scope=="" && obj.editor.Encoding=="UTF-16LE"
                bytes=unicode2native(char(text),'UTF-16LE'); if obj.HasBom,bytes=[uint8([255 254]),bytes];end
                f=fopen(path,'w'); if f<0, error("ltspice:Write","Cannot write %s",path); end; c=onCleanup(@()fclose(f)); fwrite(f,bytes,'uint8'); clear c; return
            end
            f=fopen(path,'w','n','UTF-8'); if f<0, error("ltspice:Write","Cannot write %s",path); end
            c=onCleanup(@()fclose(f)); fprintf(f,'%s',text); clear c
        end
        function saveNetlist(obj,path),obj.saveAs(path);end
        function writeNetlist(obj,path),obj.saveAs(path);end
        function writeLines(obj,stream),fprintf(stream,'%s',obj.Text);end
        % ---------------------------------------------------------------- spicelib spellings
        function set_parameter(obj,varargin),obj.setParameter(varargin{:});end
        function x=get_parameter(obj,varargin),x=obj.getParameter(varargin{:});end
        function x=get_all_parameter_names(obj),x=obj.getAllParameterNames();end
        function set_parameters(obj,varargin),obj.setParameters(varargin{:});end
        function set_component_value(obj,varargin),obj.setComponentValue(varargin{:});end
        function set_component_values(obj,varargin),obj.setComponentValues(varargin{:});end
        function x=get_component_value(obj,varargin),x=obj.getComponentValue(varargin{:});end
        function x=get_component_floatvalue(obj,varargin),x=obj.getComponentFloatValue(varargin{:});end
        function x=get_component_nodes(obj,varargin),x=obj.getComponentNodes(varargin{:});end
        function x=get_component(obj,varargin),x=obj.getComponent(varargin{:});end
        function x=get_component_attribute(obj,varargin),x=obj.getComponentAttribute(varargin{:});end
        function set_component_attribute(obj,varargin),obj.setComponentAttribute(varargin{:});end
        function x=get_component_parameters(obj,varargin),x=obj.getComponentParameters(varargin{:});end
        function set_component_parameters(obj,varargin),obj.setComponentParameters(varargin{:});end
        function x=get_components(obj,varargin),x=obj.getComponents(varargin{:});end
        function add_component(obj,varargin),obj.addComponent(varargin{:});end
        function remove_component(obj,varargin),obj.removeComponent(varargin{:});end
        function set_element_model(obj,varargin),obj.setElementModel(varargin{:});end
        function x=get_all_nodes(obj),x=obj.getAllNodes();end
        function x=get_subcircuit_names(obj),x=obj.getSubcircuitNames();end
        function x=get_subcircuit(obj,varargin),x=obj.getSubcircuit(varargin{:});end
        function x=get_subcircuit_named(obj,varargin),x=obj.getSubcircuitNamed(varargin{:});end
        function x=modified_subcircuits(obj),x=obj.modifiedSubcircuits();end
        function x=get_control_sections(obj),x=obj.getControlSections();end
        function add_control_section(obj,varargin),obj.addControlSection(varargin{:});end
        function x=remove_control_section(obj,varargin),x=obj.removeControlSection(varargin{:});end
        function add_library_search_paths(obj,varargin),obj.addLibrarySearchPaths(varargin{:});end
        function set_custom_library_paths(obj,varargin),obj.setCustomLibraryPaths(varargin{:});end
        function x=find_library(obj,varargin),x=obj.findLibrary(varargin{:});end
        function x=find_subckt_in_included_libs(obj,varargin),x=obj.findSubcktInIncludedLibs(varargin{:});end
        function x=find_subckt_in_lib(obj,varargin),x=obj.findSubcktInLib(varargin{:});end
        function x=begin_update(obj),x=obj.beginUpdate();end
        function end_update(obj,varargin),obj.endUpdate(varargin{:});end
        function x=class_for_instruction(obj,varargin),x=obj.classForInstruction(varargin{:});end
        function x=remove_Xinstruction(obj,varargin),x=obj.removeXInstruction(varargin{:});end
        function prepare_for_simulator(obj,varargin),obj.prepareForSimulator(varargin{:});end
        function write_lines(obj,varargin),obj.writeLines(varargin{:});end
        function add_instruction(obj,varargin),obj.addInstruction(varargin{:});end
        function add_instructions(obj,varargin),obj.addInstructions(varargin{:});end
        function x=remove_instruction(obj,varargin),x=obj.removeInstruction(varargin{:});end
        function x=reset_netlist(obj,varargin),x=obj.resetNetlist(varargin{:});end
        function x=is_read_only(obj),x=obj.isReadOnly();end
        function save_as(obj,varargin),obj.saveAs(varargin{:});end
        function save_netlist(obj,varargin),obj.saveAs(varargin{:});end
        function write_netlist(obj,varargin),obj.saveAs(varargin{:});end
    end
    % -------------------------------------------------------------------- scope plumbing
    methods (Access=protected)
        function loadFile(obj,path,encoding)
            arguments, obj, path (1,1) string {mustBeFile}, encoding (1,1) string="autodetect", end
            obj.UpdatePermission="Initializing";
            [text,detected,bom]=localReadText(path,encoding);
            obj.SourcePath=path; obj.Encoding=detected; obj.HasBom=bom; obj.TextStore=text; obj.LineEnding=obj.detectLineEnding(char(text));[~,obj.CircuitName]=fileparts(path);
            first=strtrim(extractBefore(text+newline,newline));
            if isempty(obj.LibraryPaths)&&startsWith(first,"*")&&endsWith(lower(first),".asc"),obj.LibraryPaths=localDefaultLibraryPaths();end
            obj.UpdatePermission="Inform";
        end
        function recordUpdate(obj,name,value,type)
            % Same merge rule as spicelib Updates.add_update.
            obj.Modified=true;
            switch obj.Scope
                case "instance", obj.Parent.recordUpdate(obj.ScopeName+":"+name,value,type); return
                case "named", obj.Parent.recordUpdate(name,value,type); return
            end
            if obj.UpdatePermission~="Inform", return, end
            name=string(name); value=string(value); type=string(type);
            for k=1:numel(obj.NetlistUpdates)
                u=obj.NetlistUpdates(k);
                if u.Name==name&&(name~="INSTRUCTION"||u.Value==value)&&(u.Type==type||type=="InvalidUpdate")
                    if type~="InvalidUpdate",obj.NetlistUpdates(k).Type=type;end
                    obj.NetlistUpdates(k).Value=value; return
                end
            end
            obj.NetlistUpdates(end+1)=struct('Name',name,'Value',value,'Type',type);
        end
        function requireWritable(obj)
            if obj.beginUpdate()=="Deny",obj.readOnlyError();end
        end
        function readOnlyError(obj)
            if obj.Scope=="named"&&strlength(obj.LibraryPath)>0
                error("ltspice:ReadOnlySubcircuit","Subcircuit %s comes from library %s and is read-only. Edit it through an instance reference such as X1:R1, which clones it into the netlist.",obj.ScopeName,obj.LibraryPath);
            end
            error("ltspice:ReadOnly","The netlist is read-only.");
        end
        function view=makeView(obj,scope,scopeName)
            view=ltspice.SpiceCircuit(); view.Parent=obj; view.Scope=scope; view.ScopeName=string(scopeName);
            view.LineEnding=obj.LineEnding; view.UpdatePermission="Inform";
        end
        function view=libraryView(obj,text,path,name)
            view=[]; lines=splitlines(text); definitions=obj.subcircuitDefinitions(lines,1);
            if isempty(definitions),return,end
            match=find(strcmpi([definitions.name],name)&[definitions.depth]==1,1); if isempty(match),return,end
            view=ltspice.SpiceCircuit(); view.Parent=obj; view.Scope="named"; view.ScopeName=definitions(match).name;
            view.LibraryPath=string(path); view.LineEnding=obj.LineEnding; view.UpdatePermission="Deny";
            view.LibraryText=join(lines(definitions(match).first:definitions(match).last),obj.LineEnding);
        end
        function key=pathKey(obj)
            switch obj.Scope
                case "instance", key=obj.Parent.pathKey()+"/"+obj.ScopeName;
                case "named", key=obj.Parent.pathKey()+"#"+upper(obj.ScopeName);
                otherwise, key="";
            end
        end
        function [target,local]=resolveReference(obj,reference)
            reference=string(reference); head=extractBefore(reference,":"); local=extractAfter(reference,":");
            if ~startsWith(upper(strtrim(head)),"X"),error("ltspice:ComponentNotFound","Only subcircuit instances contain components: %s",reference);end
            target=obj.getSubcircuit(head);
            if contains(local,":"),[target,local]=target.resolveReference(local);end
        end
        function [text,fromLibrary]=subcircuitSource(obj,name)
            % Definition text of NAME as seen from this scope: here, then the enclosing scopes, then libraries.
            lines=splitlines(obj.Text); definitions=obj.subcircuitDefinitions(lines,2); fromLibrary=false;
            if ~isempty(definitions)
                match=find(strcmpi([definitions.name],name)&[definitions.depth]==1,1);
                if ~isempty(match),text=join(lines(definitions(match).first:definitions(match).last),obj.LineEnding);return,end
            end
            if ~isempty(obj.Parent),[text,fromLibrary]=obj.Parent.subcircuitSource(name);return,end
            view=obj.findSubcktInIncludedLibs(name);
            if isempty(view),text="";else,text=view.LibraryText;fromLibrary=true;end
        end
        function model=instanceModel(obj,reference)
            [parts,valueIndex]=obj.componentTokens(reference);model=parts(valueIndex);
        end
        function answer=cloneActive(obj,reference)
            model=obj.instanceModel(reference);suffix="_"+extractBefore(strtrim(reference)+" "," ");
            answer=endsWith(upper(model),upper(suffix))&&any(strcmpi(obj.getSubcircuitNames(),model));
        end
        function text=instanceBlockText(obj,reference)
            model=obj.instanceModel(reference);
            if obj.cloneActive(reference),text=obj.definitionBlock(model);return,end
            text=obj.subcircuitSource(model);
            if strlength(text)==0,error("ltspice:SubcircuitNotFound","Subcircuit not found: %s",model);end
        end
        function ensureClone(obj,reference)
            if obj.cloneActive(reference),return,end
            model=obj.instanceModel(reference); source=obj.subcircuitSource(model);
            if strlength(source)==0,error("ltspice:SubcircuitNotFound","Subcircuit not found: %s",model);end
            [parts,valueIndex,index,stop,lines]=obj.componentTokens(reference); instance=parts(1); cloneName=model+"_"+instance;
            parts(valueIndex)=cloneName; lines=localReplaceSpan(lines,index,stop,join(parts," "));
            if ~any(strcmpi(obj.getSubcircuitNames(),cloneName))
                block=splitlines(source); block(1)=localRenameSubckt(block(1),cloneName);
                lines=obj.insertLines(lines,block,false);
            end
            obj.Text=join(lines,obj.LineEnding);
            obj.recordUpdate("CLONE("+model+")",model,"CloneSubcircuit");
            obj.recordUpdate(instance,cloneName,"UpdateComponentValue");
        end
        function writeInstanceBlock(obj,reference,text)
            obj.requireWritable(); obj.ensureClone(reference); model=obj.instanceModel(reference);
            block=splitlines(text); block(1)=localRenameSubckt(block(1),model);
            obj.writeDefinitionBlock(model,join(block,obj.LineEnding),"");
        end
        function discardClone(obj,reference)
            if ~obj.cloneActive(reference),return,end
            model=obj.instanceModel(reference);suffix="_"+extractBefore(strtrim(reference)+" "," ");original=extractBefore(model,strlength(model)-strlength(suffix)+1);
            [parts,valueIndex,index,stop,lines]=obj.componentTokens(reference);parts(valueIndex)=original;lines=localReplaceSpan(lines,index,stop,join(parts," "));
            [first,last]=obj.definitionRange(lines,model);lines(first:last)=[];
            obj.Text=join(lines,obj.LineEnding);
        end
        function renameClone(obj,reference,newName)
            obj.ensureClone(reference); model=obj.instanceModel(reference); lines=splitlines(obj.Text);
            [first,~]=obj.definitionRange(lines,model); lines(first)=localRenameSubckt(lines(first),newName); obj.Text=join(lines,obj.LineEnding);
            [parts,valueIndex,index,stop,lines]=obj.componentTokens(reference);parts(valueIndex)=newName;obj.Text=join(localReplaceSpan(lines,index,stop,join(parts," ")),obj.LineEnding);
            obj.recordUpdate(parts(1),newName,"UpdateComponentValue");
        end
        function text=definitionBlock(obj,name)
            lines=splitlines(obj.Text);[first,last]=obj.definitionRange(lines,name);text=join(lines(first:last),obj.LineEnding);
        end
        function writeDefinitionBlock(obj,name,text,originalKey)
            lines=splitlines(obj.Text);[first,last]=obj.definitionRange(lines,name);
            if strlength(originalKey)>0
                top=obj.editor;if ~any(string({top.DefinitionOriginals.Key})==originalKey),top.DefinitionOriginals(end+1)=struct('Key',originalKey,'Text',join(lines(first:last),obj.LineEnding));end
            end
            lines=[lines(1:first-1);splitlines(string(text));lines(last+1:end)];obj.Text=join(lines,obj.LineEnding);
        end
        function [first,last]=definitionRange(obj,lines,name)
            definitions=obj.subcircuitDefinitions(lines,2);
            if isempty(definitions),error("ltspice:SubcircuitNotFound","Subcircuit not found: %s",name);end
            match=find(strcmpi([definitions.name],name)&[definitions.depth]==1,1);
            if isempty(match),error("ltspice:SubcircuitNotFound","Subcircuit not found: %s",name);end
            first=definitions(match).first;last=definitions(match).last;
        end
        function lines=insertLines(obj,lines,newLines,beforeBackanno)
            % Before .backanno (when asked) or .end in a netlist, before .ends in a subcircuit view.
            newLines=string(newLines(:));
            if obj.Scope==""
                ends=find(~cellfun(@isempty,regexpi(cellstr(lines),'^\s*\.end\s*$','once')));
                if isempty(ends),error("ltspice:MissingEnd","The netlist has no .end directive.");end
                at=ends(end);
                if beforeBackanno
                    back=find(~cellfun(@isempty,regexpi(cellstr(lines),'^\s*\.backanno(?:\s|$)','once')));back=back(back<at);
                    if ~isempty(back),at=back(end);end
                end
            else
                ends=find(~cellfun(@isempty,regexpi(cellstr(lines),'^\s*\.ends(?:\s|$)','once')));
                if isempty(ends),error("ltspice:MissingEnds","The subcircuit has no .ends directive.");end
                at=ends(end);
            end
            lines=[lines(1:at-1);newLines;lines(at:end)];
        end
        function paths=simulatorLibraryPaths(obj)
            if ~obj.SimulatorPathsSet,obj.SimulatorPaths=localDefaultLibraryPaths();obj.SimulatorPathsSet=true;end
            paths=obj.SimulatorPaths;
        end
        function files=includedFiles(obj,lines,skipTitle)
            files=strings(0,1);first=1;if skipTitle,first=2;end
            if skipTitle,topMask=obj.lineScopes(lines);else,topMask=true(numel(lines),1);end
            for k=first:numel(lines)
                if ~topMask(k),continue,end
                t=regexp(char(lines(k)),'(?i)^\s*\.(?:lib|inc|include)\s+("[^"]+"|\S+)','tokens','once');
                if isempty(t),continue,end
                path=obj.findLibrary(strip(string(t{1}),'both','"'));if strlength(path)>0,files(end+1,1)=path;end %#ok<AGROW>
            end
        end
    end
    methods (Access=protected)
        function [index,extent,lines]=findParameter(obj,name,required)
            % extent = [assignment start, end, value start, value end] on the .param line.
            lines=splitlines(obj.Text);[topMask,scopeNames]=obj.lineScopes(lines);index=[];extent=[];hits=0;nested=strings(0,1);
            for k=2:numel(lines)
                if isempty(regexp(lines(k),'(?i)^\s*\.param\s','once')),continue,end
                [tokens,extents]=regexp(char(lines(k)),'([A-Za-z_]\w*)\s*=\s*(\{[^\}]*\}|"[^"]*"|[^\s;]+)','tokens','tokenExtents');
                [starts,ends]=regexp(char(lines(k)),'([A-Za-z_]\w*)\s*=\s*(\{[^\}]*\}|"[^"]*"|[^\s;]+)');
                for j=1:numel(tokens)
                    if ~strcmpi(tokens{j}{1},name),continue,end
                    if ~topMask(k),nested(end+1)=scopeNames(k);continue,end %#ok<AGROW>
                    hits=hits+1;index=k;extent=[starts(j),ends(j),extents{j}(2,1),extents{j}(2,2)];
                end
            end
            if hits>1,error("ltspice:AmbiguousParameter","Parameter is defined more than once: %s",name);end
            if isempty(index)&&required
                nested(nested=="")=[];
                if ~isempty(nested),error("ltspice:ParameterInSubcircuit","Parameter %s exists only inside subcircuit(s): %s. Edit that subcircuit explicitly.",name,join(unique(nested),", "));end
                error("ltspice:ParameterNotFound","Parameter not found: %s",name);
            end
        end
        function [index,stop,line,lines]=componentSpan(obj,reference)
            % The logical line of a component in this scope, with its "+" continuation lines.
            lines=splitlines(obj.Text);[topMask,scopeNames]=obj.lineScopes(lines);p="(?i)^\s*"+regexptranslate('escape',char(strtrim(reference)))+"(?:\s|$)";
            matches=find(~cellfun(@isempty,regexp(cellstr(lines),char(p),'once')));matches(matches==1)=[];topMatches=matches(topMask(matches));
            if numel(topMatches)>1,error("ltspice:AmbiguousComponent","Component reference occurs more than once: %s",reference);end
            if isempty(topMatches)
                nested=matches(~topMask(matches));if ~isempty(nested),scopes=unique(scopeNames(nested));scopes(scopes=="")=[];error("ltspice:ComponentInSubcircuit","Component %s exists only inside subcircuit(s): %s. Address it through an instance, such as X1:%s.",reference,join(scopes,", "),reference);end
                error("ltspice:ComponentNotFound","Component not found: %s",reference);
            end
            index=topMatches(1);stop=index;while stop<numel(lines)&&startsWith(strtrim(lines(stop+1)),"+"),stop=stop+1;end
            line=strtrim(lines(index));for k=index+1:stop,line=line+" "+strtrim(extractAfter(strtrim(lines(k)),1));end
        end
        function [parts,valueIndex,index,stop,lines]=componentTokens(obj,reference)
            [index,stop,line,lines]=obj.componentSpan(reference);parts=localTokens(line);prefix=upper(extractBetween(parts(1),1,1));
            fixed=struct('R',4,'C',4,'L',4,'D',4,'V',4,'I',4,'B',4,'E',6,'G',6,'F',5,'H',5,'Q',5,'J',5,'M',6,'K',4,'T',6,'S',6,'W',5,'O',6,'U',6,'Z',5);
            if prefix=="X"
                cutoff=find(contains(parts,"=")|strcmpi(parts,"params:"),1);if isempty(cutoff),valueIndex=numel(parts);else,valueIndex=cutoff-1;end
            elseif any(prefix==["V","I"])&&numel(parts)>=4
                % A source value runs from after the nodes to the first key=value (DC 1 AC 1, PULSE(...)).
                last=numel(parts);parameter=find(contains(parts(4:end),"="),1);if ~isempty(parameter),last=parameter+2;end
                if last>4,parts=[parts(1:3),join(parts(4:last)," "),parts(last+1:end)];end,valueIndex=4;
            elseif isfield(fixed,prefix)
                valueIndex=min(fixed.(prefix),numel(parts));parameter=find(contains(parts,"="),1);
                if prefix~="B"&&~isempty(parameter)&&parameter<=valueIndex,valueIndex=max(parameter-1,2);end
            else
                nonParameter=find(~contains(parts,"="));valueIndex=nonParameter(end);
            end
        end
        function [topMask,scopeNames]=lineScopes(obj,lines)
            topMask=true(numel(lines),1);scopeNames=strings(numel(lines),1);definitions=obj.subcircuitDefinitions(lines,2);
            for index=find([definitions.depth]==1)
                first=definitions(index).first;last=definitions(index).last;topMask(first:last)=false;scopeNames(first:last)=definitions(index).name;
            end
        end
        function definitions=subcircuitDefinitions(~,lines,firstLine)
            % Nested .subckt/.ends blocks from FIRSTLINE on; an unmatched trailing .ends (a view's own) is ignored.
            definitions=struct('name',{},'first',{},'last',{},'depth',{});stack=zeros(0,1);
            for k=firstLine:numel(lines)
                s=strtrim(lines(k));opening=regexp(s,'(?i)^\.subckt\s+(\S+)','tokens','once');
                if ~isempty(opening)
                    index=numel(definitions)+1;definitions(index)=struct('name',string(opening{1}),'first',k,'last',0,'depth',numel(stack)+1);stack=[stack;index]; %#ok<AGROW>
                elseif ~isempty(regexp(s,'(?i)^\.ends(?:\s|$)','once'))&&~isempty(stack)
                    definitions(stack(end)).last=k;stack=stack(1:end-1);
                end
            end
            if ~isempty(stack),names=join([definitions(stack).name],", ");error("ltspice:UnterminatedSubcircuit","Subcircuit definition has no matching .ends: %s",names);end
        end
    end
    methods (Static,Access=private)
        function ending=detectLineEnding(raw)
            if contains(raw,sprintf('\r\n')),ending=string(sprintf('\r\n'));elseif contains(raw,sprintf('\r')),ending=string(sprintf('\r'));else,ending=string(newline);end
        end
    end
    methods (Static)
        function v=formatValue(value)
            % Numbers use spicelib's engineering suffixes (k, Meg, m, u, n, p, f, g, t), at full precision.
            if (isnumeric(value)||islogical(value))&&isscalar(value)&&isfinite(value)
                v=localFormatEng(double(value));
            elseif (isstring(value)&&isscalar(value))||(ischar(value)&&(isrow(value)||isempty(value)))
                v=string(value);
            else
                error("ltspice:Value","Value must be a finite scalar or text.");
            end
        end
    end
end
function v=localFormatEng(value)
if value==0,v="0";return,end
exponent=floor(log10(abs(value))/3+1e-12);
suffixes=containers.Map({-5,-4,-3,-2,-1,1,2,3,4},{'f','p','n','u','m','k','Meg','g','t'});
if exponent==0,v=string(sprintf('%.15g',value));
elseif isKey(suffixes,exponent),v=string(sprintf('%.15g',value*1000^(-exponent)))+suffixes(exponent);
else,v=string(sprintf('%.15E',value));end
end
function values=localPairs(args)
if isscalar(args)&&isstruct(args{1}),values=args{1};return,end
if mod(numel(args),2)~=0,error("ltspice:NameValue","Give a struct or name-value pairs.");end
values=struct();for k=1:2:numel(args),values.(char(args{k}))=args{k+1};end
end
function key=localParameterKey(parameters,name)
names=string(fieldnames(parameters));match=names(strcmpi(names,matlab.lang.makeValidName(char(name))));
if isempty(match),key="";else,key=match(1);end
end
function parts=localTokens(line)
parts=string(regexp(char(line),'(?:[^\s\{"\(]|\{[^\}]*\}|"[^"]*"|\([^\)]*\))+','match'));
end
function lines=localReplaceSpan(lines,index,stop,line)
lines(index)=line;lines(index+1:stop)=[];
end
function line=localRenameSubckt(line,name)
line=string(regexprep(char(line),'(?i)^(\s*\.subckt\s+)\S+',['$1',char(name)],'once'));
end
function path=localExpandHome(path)
if startsWith(path,"~")
    home=string(getenv("USERPROFILE"));if strlength(home)==0,home=string(getenv("HOME"));end
    path=home+extractAfter(path,1);
end
end
function paths=localDefaultLibraryPaths()
try, paths=string(ltspice.LTspice.getDefaultLibraryPaths());paths=paths(:)';catch, paths=strings(1,0);end
end
function [text,encoding,bom]=localReadText(path,encoding)
if nargin<2,encoding="autodetect";end
f=fopen(path,'r');if f<0,error("ltspice:Read","Cannot read %s",path);end;c=onCleanup(@()fclose(f));bytes=fread(f,Inf,'*uint8')';clear c
bom=false;
if encoding=="autodetect"
    if numel(bytes)>=2&&bytes(1)==255&&bytes(2)==254,encoding="UTF-16LE";
    elseif numel(bytes)>=2&&bytes(2)==0,encoding="UTF-16LE";
    else,encoding="UTF-8";end
end
if encoding=="UTF-16LE"
    if numel(bytes)>=2&&bytes(1)==255&&bytes(2)==254,bytes=bytes(3:end);bom=true;end
    text=string(native2unicode(bytes,'UTF-16LE'));
else
    if numel(bytes)>=3&&isequal(bytes(1:3),uint8([239 187 191])),bytes=bytes(4:end);end
    text=string(native2unicode(bytes,char(encoding)));
end
end
function value=localEngineeringNumber(text)
s=lower(char(strtrim(text))); tokens=regexp(s,'^([-+]?[0-9]*\.?[0-9]+(?:e[-+]?[0-9]+)?)(meg|mil|[tgkmunpf]?)','tokens','once');if isempty(tokens),value=NaN;return,end
value=str2double(tokens{1}); factors=struct('t',1e12,'g',1e9,'meg',1e6,'k',1e3,'m',1e-3,'mil',25.4e-6,'u',1e-6,'n',1e-9,'p',1e-12,'f',1e-15);suffix=tokens{2};if ~isempty(suffix),value=value*factors.(suffix);end
end
