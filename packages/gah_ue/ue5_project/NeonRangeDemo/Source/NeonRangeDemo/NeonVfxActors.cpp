// 激光弹道束与击碎发光火花实现
#include "NeonVfxActors.h"
#include "NeonRangeDemo.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "UObject/ConstructorHelpers.h"

ANeonTracerActor::ANeonTracerActor()
{
	PrimaryActorTick.bCanEverTick = true;
	BeamMesh = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("BeamMesh"));
	RootComponent = BeamMesh;
	BeamMesh->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	BeamMesh->SetCastShadow(false);

	static ConstructorHelpers::FObjectFinder<UStaticMesh> CubeFinder(TEXT("/Engine/BasicShapes/Cube.Cube"));
	if (CubeFinder.Succeeded())
	{
		BeamMesh->SetStaticMesh(CubeFinder.Object);
	}
}

void ANeonTracerActor::InitBeam(const FVector& Start, const FVector& End, const FLinearColor& Color, float Thickness, float Duration)
{
	const FVector Delta = End - Start;
	const float Dist = FMath::Max(10.0f, Delta.Size());
	const FVector Mid = (Start + End) * 0.5f;
	const FRotator Rot = Delta.Rotation();

	SetActorLocationAndRotation(Mid, Rot);
	LengthScale = Dist / 100.0f;
	BaseThickness = Thickness / 100.0f;
	LifeTime = FMath::Max(0.03f, Duration);
	Age = 0.0f;
	BeamMesh->SetWorldScale3D(FVector(LengthScale, BaseThickness, BaseThickness));

	BeamMID = NeonMaterials::CreateNeonMID(this, Color, BaseEmissive, 0.1f, 0.0f);
	if (BeamMID)
	{
		BeamMesh->SetMaterial(0, BeamMID);
	}
}

void ANeonTracerActor::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	Age += DeltaTime;
	const float Alpha = FMath::Clamp(1.0f - (Age / LifeTime), 0.0f, 1.0f);
	if (Alpha <= 0.0f)
	{
		Destroy();
		return;
	}
	const float CurThick = FMath::Max(0.002f, BaseThickness * Alpha);
	BeamMesh->SetWorldScale3D(FVector(LengthScale, CurThick, CurThick));
	if (BeamMID)
	{
		BeamMID->SetScalarParameterValue(TEXT("EmissivePower"), BaseEmissive * Alpha * Alpha);
	}
}

ANeonSparkActor::ANeonSparkActor()
{
	PrimaryActorTick.bCanEverTick = true;
	SparkMesh = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("SparkMesh"));
	RootComponent = SparkMesh;
	SparkMesh->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	SparkMesh->SetCastShadow(false);

	static ConstructorHelpers::FObjectFinder<UStaticMesh> CubeFinder(TEXT("/Engine/BasicShapes/Cube.Cube"));
	if (CubeFinder.Succeeded())
	{
		SparkMesh->SetStaticMesh(CubeFinder.Object);
	}
}

void ANeonSparkActor::InitSpark(const FVector& InVelocity, const FLinearColor& Color, float InSize, float InLife)
{
	Velocity = InVelocity;
	BaseSize = InSize;
	LifeTime = FMath::Max(0.12f, InLife);
	Age = 0.0f;
	SpinRate = FRotator(
		FMath::FRandRange(-420.0f, 420.0f),
		FMath::FRandRange(-420.0f, 420.0f),
		FMath::FRandRange(-420.0f, 420.0f));
	SparkMesh->SetWorldScale3D(FVector(BaseSize));

	SparkMID = NeonMaterials::CreateNeonMID(this, Color, 16.0f, 0.15f, 0.1f);
	if (SparkMID)
	{
		SparkMesh->SetMaterial(0, SparkMID);
	}
}

void ANeonSparkActor::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	Age += DeltaTime;
	const float Alpha = FMath::Clamp(1.0f - (Age / LifeTime), 0.0f, 1.0f);
	if (Alpha <= 0.0f)
	{
		Destroy();
		return;
	}
	Velocity.Z -= 920.0f * DeltaTime;
	Velocity *= FMath::Max(0.0f, 1.0f - 1.4f * DeltaTime);
	AddActorWorldOffset(Velocity * DeltaTime);
	AddActorLocalRotation(SpinRate * DeltaTime);

	const float S = FMath::Max(0.01f, BaseSize * FMath::Pow(Alpha, 0.7f));
	SparkMesh->SetWorldScale3D(FVector(S));
	if (SparkMID)
	{
		SparkMID->SetScalarParameterValue(TEXT("EmissivePower"), 18.0f * Alpha);
	}
}

void ANeonSparkActor::SpawnBurst(
	UWorld* World,
	const FVector& Origin,
	const FVector& Normal,
	const FLinearColor& Color,
	int32 Count,
	float Speed)
{
	if (!World)
	{
		return;
	}
	const FVector SafeNormal = Normal.IsNearlyZero() ? FVector::UpVector : Normal.GetSafeNormal();
	FActorSpawnParameters Params;
	Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;

	for (int32 i = 0; i < Count; ++i)
	{
		ANeonSparkActor* Spark = World->SpawnActor<ANeonSparkActor>(
			ANeonSparkActor::StaticClass(), Origin, FRotator::ZeroRotator, Params);
		if (!Spark)
		{
			continue;
		}
		const FVector RandDir = FMath::VRandCone(SafeNormal, FMath::DegreesToRadians(72.0f));
		const float Spd = Speed * FMath::FRandRange(0.45f, 1.25f);
		FVector Vel = RandDir * Spd;
		Vel.Z += FMath::FRandRange(90.0f, 260.0f);
		Spark->InitSpark(
			Vel,
			Color,
			FMath::FRandRange(0.08f, 0.19f),
			FMath::FRandRange(0.26f, 0.52f));
	}
}
