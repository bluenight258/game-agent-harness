// NEON RANGE 主模块实现与动态材质工厂
#include "NeonRangeDemo.h"
#include "Modules/ModuleManager.h"
#include "Materials/MaterialInterface.h"
#include "Materials/MaterialInstanceDynamic.h"

IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, NeonRangeDemo, "NeonRangeDemo");

namespace NeonMaterials
{
	UMaterialInterface* GetBaseDynamicMaterial()
	{
		static TWeakObjectPtr<UMaterialInterface> CachedMat;
		if (!CachedMat.IsValid())
		{
			UMaterialInterface* Loaded = LoadObject<UMaterialInterface>(
				nullptr, TEXT("/Game/NeonRange/Materials/M_NeonDynamic.M_NeonDynamic"));
			if (!Loaded)
			{
				Loaded = LoadObject<UMaterialInterface>(
					nullptr, TEXT("/Engine/BasicShapes/BasicShapeMaterial.BasicShapeMaterial"));
			}
			CachedMat = Loaded;
		}
		return CachedMat.Get();
	}

	UMaterialInstanceDynamic* CreateNeonMID(
		UObject* Outer,
		const FLinearColor& Color,
		float EmissivePower,
		float Roughness,
		float Metallic)
	{
		UMaterialInterface* BaseMat = GetBaseDynamicMaterial();
		if (!BaseMat || !Outer)
		{
			return nullptr;
		}
		UMaterialInstanceDynamic* MID = UMaterialInstanceDynamic::Create(BaseMat, Outer);
		if (MID)
		{
			MID->SetVectorParameterValue(TEXT("BaseColor"), Color);
			MID->SetVectorParameterValue(TEXT("Color"), Color);
			MID->SetScalarParameterValue(TEXT("EmissivePower"), EmissivePower);
			MID->SetScalarParameterValue(TEXT("Roughness"), Roughness);
			MID->SetScalarParameterValue(TEXT("Metallic"), Metallic);
		}
		return MID;
	}
}
