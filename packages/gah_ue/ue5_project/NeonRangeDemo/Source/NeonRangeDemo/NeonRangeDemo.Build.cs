// NEON RANGE 主模块依赖配置（零外部插件硬依赖，保证快速稳定编译）

using UnrealBuildTool;

public class NeonRangeDemo : ModuleRules
{
	public NeonRangeDemo(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

		PublicDependencyModuleNames.AddRange(new string[]
		{
			"Core",
			"CoreUObject",
			"Engine",
			"InputCore"
		});

		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"Slate",
			"SlateCore"
		});
	}
}
