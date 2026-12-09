// NEON RANGE UE 5.8.4 Editor 构建目标配置

using UnrealBuildTool;

public class NeonRangeDemoEditorTarget : TargetRules
{
	public NeonRangeDemoEditorTarget(TargetInfo Target) : base(Target)
	{
		Type = TargetType.Editor;
		DefaultBuildSettings = BuildSettingsVersion.V7;
		IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_8;
		ExtraModuleNames.Add("NeonRangeDemo");
	}
}
