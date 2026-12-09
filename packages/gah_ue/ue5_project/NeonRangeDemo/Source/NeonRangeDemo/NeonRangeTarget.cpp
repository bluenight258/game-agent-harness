// 多类型霓虹战术靶标 Actor 实现
#include "NeonRangeTarget.h"
#include "NeonRangeDemo.h"
#include "NeonVfxActors.h"
#include "Components/SceneComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "UObject/ConstructorHelpers.h"

ANeonRangeTarget::ANeonRangeTarget()
{
	PrimaryActorTick.bCanEverTick = true;

	PivotRoot = CreateDefaultSubobject<USceneComponent>(TEXT("PivotRoot"));
	RootComponent = PivotRoot;

	OuterFrame = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("OuterFrame"));
	OuterFrame->SetupAttachment(PivotRoot);
	OuterFrame->SetCollisionProfileName(TEXT("BlockAllDynamic"));

	GlowRing = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("GlowRing"));
	GlowRing->SetupAttachment(PivotRoot);
	GlowRing->SetCollisionProfileName(TEXT("BlockAllDynamic"));

	BullseyeCore = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("BullseyeCore"));
	BullseyeCore->SetupAttachment(PivotRoot);
	BullseyeCore->SetCollisionProfileName(TEXT("BlockAllDynamic"));

	HealthBarMesh = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("HealthBarMesh"));
	HealthBarMesh->SetupAttachment(PivotRoot);
	HealthBarMesh->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	HealthBarMesh->SetCastShadow(false);

	static ConstructorHelpers::FObjectFinder<UStaticMesh> CylFinder(TEXT("/Engine/BasicShapes/Cylinder.Cylinder"));
	static ConstructorHelpers::FObjectFinder<UStaticMesh> SphereFinder(TEXT("/Engine/BasicShapes/Sphere.Sphere"));
	static ConstructorHelpers::FObjectFinder<UStaticMesh> CubeFinder(TEXT("/Engine/BasicShapes/Cube.Cube"));

	if (CylFinder.Succeeded())
	{
		OuterFrame->SetStaticMesh(CylFinder.Object);
		GlowRing->SetStaticMesh(CylFinder.Object);
		// Cylinder 默认沿 Z 轴，旋转 90 度 Pitch 使其朝向 -X（面向玩家）
		OuterFrame->SetRelativeRotation(FRotator(90.0f, 0.0f, 0.0f));
		GlowRing->SetRelativeRotation(FRotator(90.0f, 0.0f, 0.0f));
	}
	if (SphereFinder.Succeeded())
	{
		BullseyeCore->SetStaticMesh(SphereFinder.Object);
	}
	if (CubeFinder.Succeeded())
	{
		HealthBarMesh->SetStaticMesh(CubeFinder.Object);
	}

	OuterFrame->SetRelativeScale3D(FVector(1.05f, 1.05f, 0.14f));
	GlowRing->SetRelativeScale3D(FVector(0.84f, 0.84f, 0.18f));
	BullseyeCore->SetRelativeScale3D(FVector(0.36f, 0.36f, 0.36f));
	BullseyeCore->SetRelativeLocation(FVector(-6.0f, 0.0f, 0.0f));

	HealthBarMesh->SetRelativeLocation(FVector(0.0f, 0.0f, 68.0f));
	HealthBarMesh->SetRelativeScale3D(FVector(0.06f, 0.95f, 0.08f));
	HealthBarMesh->SetVisibility(false);
}

void ANeonRangeTarget::ConfigurePreset(
	ENeonTargetType InType,
	const FVector& InAnchor,
	float InAmpY,
	float InAmpZ,
	float InSpeed,
	float InLifetime)
{
	TargetType = InType;
	AnchorLocation = InAnchor;
	bInitializedAnchor = true;
	MoveAmplitudeY = InAmpY;
	MoveAmplitudeZ = InAmpZ;
	MoveSpeed = InSpeed;
	MaxLifetime = InLifetime;
	AliveTime = 0.0f;
	SpawnAnim = 0.0f;
	PhaseOffset = FMath::FRandRange(0.0f, 2.0f * PI);

	switch (TargetType)
	{
	case ENeonTargetType::Standard:
		MaxHealth = 1;
		ScoreValue = 100;
		TargetScaleBase = 1.0f;
		BullseyeRadius = 23.0f;
		break;
	case ENeonTargetType::Swift:
		MaxHealth = 1;
		ScoreValue = 200;
		TargetScaleBase = 0.84f;
		BullseyeRadius = 21.0f;
		break;
	case ENeonTargetType::Heavy:
		MaxHealth = 3;
		ScoreValue = 350;
		TargetScaleBase = 1.28f;
		BullseyeRadius = 28.0f;
		break;
	case ENeonTargetType::Bonus:
		MaxHealth = 1;
		ScoreValue = 500;
		TargetScaleBase = 0.72f;
		BullseyeRadius = 26.0f;
		break;
	case ENeonTargetType::Decoy:
		MaxHealth = 1;
		ScoreValue = -150;
		TargetScaleBase = 0.95f;
		BullseyeRadius = 0.0f;
		break;
	}

	CurrentHealth = FMath::Max(1, MaxHealth);
	SetActorLocation(AnchorLocation);
	RefreshVisuals();
}

void ANeonRangeTarget::RefreshVisuals()
{
	switch (TargetType)
	{
	case ENeonTargetType::Standard:
		AccentColor = FLinearColor(0.14f, 0.78f, 1.0f, 1.0f); // 霓虹青蓝
		TargetScaleBase = 1.0f;
		BullseyeRadius = 23.0f;
		break;
	case ENeonTargetType::Swift:
		AccentColor = FLinearColor(1.0f, 0.62f, 0.08f, 1.0f); // 琥珀高速
		TargetScaleBase = 0.84f;
		BullseyeRadius = 21.0f;
		break;
	case ENeonTargetType::Heavy:
		AccentColor = FLinearColor(0.68f, 0.34f, 1.0f, 1.0f); // 紫晶护甲
		TargetScaleBase = 1.28f;
		BullseyeRadius = 28.0f;
		break;
	case ENeonTargetType::Bonus:
		AccentColor = FLinearColor(1.0f, 0.88f, 0.22f, 1.0f); // 流金加时
		TargetScaleBase = 0.72f;
		BullseyeRadius = 26.0f;
		break;
	case ENeonTargetType::Decoy:
		AccentColor = FLinearColor(1.0f, 0.14f, 0.26f, 1.0f); // 绯红诱饵
		TargetScaleBase = 0.95f;
		BullseyeRadius = 0.0f;
		break;
	}
	PivotRoot->SetRelativeScale3D(FVector(TargetScaleBase));

	const FLinearColor DarkTitanium(0.04f, 0.06f, 0.10f, 1.0f);
	const FLinearColor CoreTint = (TargetType == ENeonTargetType::Decoy)
		? FLinearColor(1.0f, 0.08f, 0.16f, 1.0f)
		: FLinearColor::LerpUsingHSV(AccentColor, FLinearColor::White, 0.45f);

	FrameMID = NeonMaterials::CreateNeonMID(this, DarkTitanium, 0.25f, 0.35f, 0.75f);
	RingMID = NeonMaterials::CreateNeonMID(this, AccentColor, TargetType == ENeonTargetType::Bonus ? 18.0f : 11.0f, 0.15f, 0.15f);
	CoreMID = NeonMaterials::CreateNeonMID(this, CoreTint, TargetType == ENeonTargetType::Bonus ? 24.0f : 16.0f, 0.1f, 0.05f);
	HealthMID = NeonMaterials::CreateNeonMID(this, AccentColor, 12.0f, 0.15f, 0.0f);

	if (FrameMID) OuterFrame->SetMaterial(0, FrameMID);
	if (RingMID) GlowRing->SetMaterial(0, RingMID);
	if (CoreMID) BullseyeCore->SetMaterial(0, CoreMID);
	if (HealthMID) HealthBarMesh->SetMaterial(0, HealthMID);

	if (TargetType == ENeonTargetType::Bonus)
	{
		OuterFrame->SetVisibility(false);
		GlowRing->SetRelativeScale3D(FVector(0.66f, 0.66f, 0.14f));
		BullseyeCore->SetRelativeScale3D(FVector(0.62f, 0.62f, 0.62f));
		BullseyeCore->SetRelativeLocation(FVector::ZeroVector);
	}
	else
	{
		OuterFrame->SetVisibility(true);
		GlowRing->SetRelativeScale3D(FVector(0.84f, 0.84f, 0.18f));
		BullseyeCore->SetRelativeScale3D(FVector(0.36f, 0.36f, 0.36f));
		BullseyeCore->SetRelativeLocation(FVector(-6.0f, 0.0f, 0.0f));
	}

	UpdateHealthBar();
}

void ANeonRangeTarget::UpdateHealthBar()
{
	if (!HealthBarMesh)
	{
		return;
	}
	const bool bShow = (MaxHealth > 1) && (CurrentHealth > 0);
	HealthBarMesh->SetVisibility(bShow);
	if (bShow)
	{
		const float Ratio = FMath::Clamp(static_cast<float>(CurrentHealth) / static_cast<float>(MaxHealth), 0.1f, 1.0f);
		HealthBarMesh->SetRelativeScale3D(FVector(0.06f, 0.96f * Ratio, 0.09f));
		if (HealthMID)
		{
			const FLinearColor BarCol = FMath::Lerp(FLinearColor(1.0f, 0.25f, 0.35f, 1.0f), AccentColor, Ratio);
			HealthMID->SetVectorParameterValue(TEXT("BaseColor"), BarCol);
			HealthMID->SetVectorParameterValue(TEXT("Color"), BarCol);
		}
	}
}

void ANeonRangeTarget::OnConstruction(const FTransform& Transform)
{
	Super::OnConstruction(Transform);
	CurrentHealth = FMath::Max(1, MaxHealth);
	RefreshVisuals();
}

void ANeonRangeTarget::BeginPlay()
{
	Super::BeginPlay();
	if (!bInitializedAnchor)
	{
		AnchorLocation = GetActorLocation();
		bInitializedAnchor = true;
		PhaseOffset = FMath::FRandRange(0.0f, 2.0f * PI);
	}
	CurrentHealth = FMath::Max(1, MaxHealth);
	SpawnAnim = 0.0f;
	RefreshVisuals();
}

void ANeonRangeTarget::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	AliveTime += DeltaTime;

	if (MaxLifetime > 0.0f && AliveTime >= MaxLifetime)
	{
		Destroy();
		return;
	}

	// 弹出弹性动画
	SpawnAnim = FMath::Min(1.0f, SpawnAnim + DeltaTime * 5.2f);
	const float Spring = 1.0f - FMath::Pow(1.0f - SpawnAnim, 3.0f);
	ScalePunch = FMath::FInterpTo(ScalePunch, 0.0f, DeltaTime, 14.0f);

	float FinalScale = TargetScaleBase * (0.15f + 0.85f * Spring + ScalePunch);
	if (MaxLifetime > 0.0f && (MaxLifetime - AliveTime) < 0.45f)
	{
		FinalScale *= FMath::Clamp((MaxLifetime - AliveTime) / 0.45f, 0.05f, 1.0f);
	}
	PivotRoot->SetRelativeScale3D(FVector(FinalScale));

	// 平滑横向/纵向战术机动
	const float T = AliveTime * MoveSpeed + PhaseOffset;
	const float OffsetY = FMath::Sin(T) * MoveAmplitudeY;
	const float OffsetZ = FMath::Cos(T * 1.45f) * MoveAmplitudeZ;
	SetActorLocation(AnchorLocation + FVector(0.0f, OffsetY, OffsetZ));

	// Bonus 金球优雅自旋 / Decoy 危险呼吸
	if (TargetType == ENeonTargetType::Bonus)
	{
		GlowRing->AddLocalRotation(FRotator(0.0f, 180.0f * DeltaTime, 0.0f));
	}
	else if (TargetType == ENeonTargetType::Decoy && RingMID && FlashTimer <= 0.0f)
	{
		const float Pulse = 7.0f + 7.0f * FMath::Abs(FMath::Sin(AliveTime * 5.5f));
		RingMID->SetScalarParameterValue(TEXT("EmissivePower"), Pulse);
	}

	// 受击白闪衰减
	if (FlashTimer > 0.0f)
	{
		FlashTimer -= DeltaTime;
		if (FlashTimer <= 0.0f && RingMID && CoreMID)
		{
			RingMID->SetVectorParameterValue(TEXT("BaseColor"), AccentColor);
			RingMID->SetScalarParameterValue(TEXT("EmissivePower"), 11.0f);
			CoreMID->SetScalarParameterValue(TEXT("EmissivePower"), 16.0f);
		}
	}
}

FNeonHitFeedback ANeonRangeTarget::ApplyShotHit(int32 Damage, const FVector& ImpactPoint, const FVector& ImpactNormal)
{
	FNeonHitFeedback FB;
	FB.AccentColor = AccentColor;
	FB.bIsDecoy = (TargetType == ENeonTargetType::Decoy);
	FB.bIsBonus = (TargetType == ENeonTargetType::Bonus);

	const FVector CoreWorld = BullseyeCore ? BullseyeCore->GetComponentLocation() : GetActorLocation();
	const float DistYZ = FVector2D::Distance(
		FVector2D(ImpactPoint.Y, ImpactPoint.Z),
		FVector2D(CoreWorld.Y, CoreWorld.Z));
	FB.bBullseye = (!FB.bIsDecoy) && (DistYZ <= BullseyeRadius * TargetScaleBase);

	const int32 EffDamage = FMath::Max(1, Damage + (FB.bBullseye && TargetType == ENeonTargetType::Heavy ? 1 : 0));
	CurrentHealth -= EffDamage;

	if (CurrentHealth <= 0)
	{
		FB.bKilled = true;
		if (FB.bIsDecoy)
		{
			FB.PointsDelta = ScoreValue; // -150
		}
		else
		{
			FB.PointsDelta = FB.bBullseye ? FMath::RoundToInt(ScoreValue * 1.5f) : ScoreValue;
		}
		if (FB.bIsBonus)
		{
			FB.TimeBonusSeconds = 3.0f;
		}
		ANeonSparkActor::SpawnBurst(
			GetWorld(),
			GetActorLocation(),
			ImpactNormal,
			AccentColor,
			FB.bIsBonus ? 18 : 13,
			FB.bIsBonus ? 580.0f : 490.0f);
		Destroy();
	}
	else
	{
		FB.bKilled = false;
		FB.PointsDelta = FB.bBullseye ? 40 : 20;
		FlashTimer = 0.09f;
		ScalePunch = 0.16f;
		if (RingMID && CoreMID)
		{
			RingMID->SetVectorParameterValue(TEXT("BaseColor"), FLinearColor::White);
			RingMID->SetScalarParameterValue(TEXT("EmissivePower"), 30.0f);
			CoreMID->SetScalarParameterValue(TEXT("EmissivePower"), 34.0f);
		}
		UpdateHealthBar();
		ANeonSparkActor::SpawnBurst(GetWorld(), ImpactPoint, ImpactNormal, FLinearColor::White, 5, 320.0f);
	}

	return FB;
}
