classdef SimCommander < ltspice.SpiceEditor
    %SIMCOMMANDER Deprecated PyLTSpice convenience API retained for parity.
    properties (SetAccess=private), Runner (1,1) ltspice.SimRunner; end
    methods
        function obj=SimCommander(path,options)
            arguments,path (1,1) string {mustBeFile};options.OutputFolder (1,1) string=string(fullfile(tempdir,"ltspice_knowhow_runs"));end
            obj.loadFile(path);obj.Runner=ltspice.SimRunner(OutputFolder=options.OutputFolder);
        end
        function task=run(obj,varargin),temporary=fullfile(obj.Runner.OutputFolder,"simcommander.cir");obj.saveAs(temporary);task=obj.Runner.run(temporary,varargin{:});end
        function answer=wait_completion(obj,varargin),answer=obj.Runner.waitCompletion(varargin{:});end
    end
end
