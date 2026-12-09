// 激光弹道束与靶子击碎发光火花粒子 Actor
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "NeonVfxActors.generated.h"

class UStaticMeshComponent;
class UMaterialInstanceDynamic;

UCLASS()
class NEONRANGEDEMO_API ANeonTracerActor : public AActor
{
	GENERATED_BODY()

public:
	ANeonTracerActor();
	void InitBeam(const FVector& Start, const FVector& End, const FLinearColor& Color, float Thickness = 1.6f, float Duration = 0.09f);
	virtual void Tick(float DeltaTime) override;

private:
	UPROPERTY()
	TObjectPtr<UStaticMeshComponent> BeamMesh;

	UPROPERTY()
	TObjectPtr<UMaterialInstanceDynamic> BeamMID;

	float Age = 0.0f;
	float LifeTime = 0.09f;
	float LengthScale = 1.0f;
	float BaseThickness = 0.02f;
	float BaseEmissive = 24.0f;
};

UCLASS()
class NEONRANGEDEMO_API ANeonSparkActor : public AActor
{
	GENERATED_BODY()

public:
	ANeonSparkActor();
	void InitSpark(const FVector& InVelocity, const FLinearColor& Color, float InSize = 0.14f, float InLife = 0.42f);
	virtual void Tick(float DeltaTime) override;

	/** 在命中点爆散一组发光霓虹碎片。 */
	static void SpawnBurst(UWorld* World, const FVector& Origin, const FVector& Normal, const FLinearColor& Color, int32 Count = 10, float Speed = 460.0f);

private:
	UPROPERTY()
	TObjectPtr<UStaticMeshComponent> SparkMesh;

	UPROPERTY()
	TObjectPtr<UMaterialInstanceDynamic> SparkMID;

	FVector Velocity = FVector::ZeroVector;
	FRotator SpinRate = FRotator::ZeroRotator;
	float Age = 0.0f;
	float LifeTime = 0.42f;
	float BaseSize = 0.14f;
};
