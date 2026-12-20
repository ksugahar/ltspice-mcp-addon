classdef Trace
    %TRACE One RAW trace (spicelib raw_write.Trace and the traces RawRead returns).
    %   T = ltspice.Trace(NAME, DATA) infers the type as spicelib does: "time"
    %   is a double-precision time axis, real data is "real" (stored as single
    %   precision in a binary RAW file) and complex data is "complex".
    %   T = ltspice.Trace(NAME, DATA, WHATTYPE, NUMERICALTYPE) sets them
    %   explicitly; a "frequency" trace needs NUMERICALTYPE ("complex" for .AC,
    %   "double" for .NOISE). StepRanges=[first last; ...] marks stepped data.
    properties (SetAccess=private)
        Name (1,1) string
        Data (:,1)
        WhatType (1,1) string
        NumericalType (1,1) string
        StepRanges (:,2) double
    end
    methods
        function obj=Trace(name,data,whattype,numericalType,options)
            arguments
                name (1,1) string
                data
                whattype (1,1) string = "voltage"
                numericalType (1,1) string = ""
                options.StepRanges (:,2) double = zeros(0,2)
            end
            if name=="time", whattype="time"; elseif name=="frequency", whattype="frequency"; end
            if numericalType==""
                if name=="time", numericalType="double";
                elseif name=="frequency"
                    error("ltspice:TraceNumericalType","For frequency plots, give the numerical type: ""complex"" for .AC analysis, ""double"" for .NOISE analysis.");
                elseif ~isreal(data), numericalType="complex";
                elseif isnumeric(data), numericalType="real";
                else, error("ltspice:TraceNumericalType","Trace data must be numeric.");
                end
            end
            if ~ismember(numericalType,["real","double","complex"]), error("ltspice:TraceNumericalType","Numerical type must be real, double or complex."); end
            obj.Name=name; obj.Data=double(data(:)); obj.WhatType=whattype; obj.NumericalType=numericalType; obj.StepRanges=options.StepRanges;
        end
        function wave=getWave(obj,step)
            % Step counts from 0, as in spicelib; without steps the whole trace is returned.
            if nargin<2, step=0; end
            if isempty(obj.StepRanges) || size(obj.StepRanges,1)==1 && obj.StepRanges(1)==1 && obj.StepRanges(2)==numel(obj.Data), wave=obj.Data; return, end
            index=double(step)+1;
            if index<1||index>size(obj.StepRanges,1), error("ltspice:StepOutOfRange","Step %d is out of range.",step); end
            r=obj.StepRanges(index,:); wave=obj.Data(r(1):r(2));
        end
        function n=getLen(obj,step), if nargin<2,step=0;end, n=numel(obj.getWave(step)); end
        function value=getPoint(obj,n,step)
            % N counts from 0 within the step.
            if nargin<3,step=0;end, wave=obj.getWave(step); value=wave(double(n)+1);
        end
        function n=length(obj),n=numel(obj.Data);end
        function wave=get_wave(obj,varargin),wave=obj.getWave(varargin{:});end
        function n=get_len(obj,varargin),n=obj.getLen(varargin{:});end
        function v=get_point(obj,varargin),v=obj.getPoint(varargin{:});end
    end
end
