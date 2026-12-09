// NEON RANGE 主模块头文件
#pragma once

#include "CoreMinimal.h"

class UMaterialInterface;
class UMaterialInstanceDynamic;
class UObject;

namespace NeonMaterials
{
	/** 加载 Harness 生成的动态发光主材质，缺失时安全降级到引擎内置基础材质。 */
	UMaterialInterface* GetBaseDynamicMaterial();

	/** 创建并配置颜色/自发光/粗糙度参数的动态材质实例。 */
	UMaterialInstanceDynamic* CreateNeonMID(
		UObject* Outer,
		const FLinearColor& Color,
		float EmissivePower = 8.0f,
		float Roughness = 0.25f,
		float Metallic = 0.2f);
}
