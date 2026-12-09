// NEON RANGE UE 5.8.4 Game 构建目标配置

using UnrealBuildTool;

public class NeonRangeDemoTarget : TargetRules
{
	public NeonRangeDemoTarget(TargetInfo Target) : base(Target)
	{
		Type = TargetType.Game;
		DefaultBuildSettings = BuildSettingsVersion.V7;
		IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_8;
		ExtraModuleNames.Add("NeonRangeDemo");
	}
}
